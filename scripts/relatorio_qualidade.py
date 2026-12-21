"""
relatorio_qualidade.py
Gera a planilha "o que arrumar no ProJuris" — os problemas de cadastro que distorcem
o painel e que só o escritório pode corrigir na origem.

Uso (na pasta do projeto, com o .env configurado):
    python -m scripts.relatorio_qualidade            -> data/qualidade_projuris.xlsx
    python -m scripts.relatorio_qualidade saida.xlsx

Cada aba é uma lista de trabalho: filtre, corrija no ProJuris e, na próxima
sincronização, o item some do relatório.
"""
from __future__ import annotations

import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

try:  # rodando dentro do projeto
    from app.refino import chave_cliente, chave_familia_tipo, estimar_area, limpar
except ImportError:  # rodando avulso (testes)
    from refino import chave_cliente, chave_familia_tipo, estimar_area, limpar

# ---------------------------------------------------------------------------
# Consultas
# ---------------------------------------------------------------------------
SQL = {
    "ativos_sem_andamento": """
        SELECT p.identificador, p.numero_cnj, p.cliente, p.assunto, p.orgao, p.responsaveis,
               max(a.data_andamento) AS ultimo_andamento
          FROM painel.processos p
          LEFT JOIN painel.andamentos a ON a.codigo_processo = p.codigo_processo
         WHERE p.situacao = 'Ativo'
         GROUP BY p.identificador, p.numero_cnj, p.cliente, p.assunto, p.orgao, p.responsaveis
        HAVING max(a.data_andamento) IS NULL OR max(a.data_andamento) < current_date - 365
         ORDER BY max(a.data_andamento) NULLS FIRST""",
    "clientes": """
        SELECT e->>'nomePessoaEnvolvido' AS nome, (e->>'codigoPessoaEnvolvido')::bigint AS codigo,
               count(DISTINCT p.identificador) AS processos
          FROM painel.processos p, jsonb_array_elements(p.dados->'processoEnvolvidoSimplificadoWs') e
         WHERE (e->>'flagCliente')::boolean
         GROUP BY 1, 2""",
    "valores": """
        SELECT identificador, numero_cnj, cliente, assunto, valor_acao::float AS valor
          FROM painel.processos
         WHERE valor_acao IS NOT NULL AND (valor_acao <= 1 OR valor_acao > 1000000000)
         ORDER BY valor_acao DESC""",
    "sem_area": """
        SELECT identificador, numero_cnj, cliente, assunto, justica, coalesce(orgao_julgador, orgao) AS orgao,
               data_cadastro
          FROM painel.processos
         WHERE (area IS NULL OR area = '') AND coalesce(situacao, '') NOT IN ('Arquivado', 'Encerrado')
         ORDER BY data_cadastro DESC""",
    "sem_polo": """
        SELECT identificador, numero_cnj, cliente, assunto, situacao, data_cadastro
          FROM painel.processos
         WHERE (envolvimento_cliente IS NULL OR envolvimento_cliente = '')
           AND coalesce(situacao, '') NOT IN ('Arquivado', 'Encerrado')
         ORDER BY data_cadastro DESC""",
    "tipos_tarefa": """
        SELECT tipo, count(*) AS tarefas FROM painel.tarefas
         WHERE tipo IS NOT NULL AND tipo <> '' GROUP BY tipo""",
    "concluidas_sem_data": """
        SELECT identificador, tipo, titulo, responsaveis, data_prevista, numero_processo
          FROM painel.tarefas
         WHERE situacao ILIKE 'Concluída%' AND data_conclusao IS NULL
         ORDER BY data_prevista DESC NULLS LAST""",
}


def coletar(con) -> dict[str, list[dict]]:
    dados = {}
    with con.cursor() as cur:
        for nome, sql in SQL.items():
            cur.execute(sql)
            colunas = [c.name for c in cur.description]
            dados[nome] = [dict(zip(colunas, linha)) for linha in cur.fetchall()]
    return dados


# ---------------------------------------------------------------------------
# Montagem das abas
# ---------------------------------------------------------------------------
def _br(d):
    if d is None or d == "":
        return ""
    if isinstance(d, str):
        try:
            d = date.fromisoformat(d[:10])
        except ValueError:
            return d
    return d.strftime("%d/%m/%Y")


def preparar(dados: dict[str, list[dict]], hoje: date | None = None) -> list[tuple[str, str, list[str], list[list]]]:
    """Devolve as abas: (nome, o que fazer, cabeçalho, linhas)."""
    hoje = hoje or date.today()
    abas = []

    linhas = []
    for r in dados["ativos_sem_andamento"]:
        ult = r["ultimo_andamento"]
        if isinstance(ult, str) and ult:
            ult = date.fromisoformat(ult[:10])
        dias = (hoje - ult).days if ult else None
        linhas.append([r["identificador"], r["numero_cnj"], r["cliente"], limpar(r["assunto"]), r["orgao"],
                       r["responsaveis"], _br(ult) or "nunca teve", dias])
    abas.append(("Ativos sem andamento",
                 "Processos com situação 'Ativo' sem nenhum andamento há mais de 1 ano (ou nunca). Confira se já terminaram e, se sim, arquive no ProJuris.",
                 ["Identificador", "Processo (CNJ)", "Cliente", "Assunto", "Órgão", "Responsáveis", "Último andamento", "Dias sem andamento"],
                 linhas))

    grupos = defaultdict(list)
    for r in dados["clientes"]:
        grupos[chave_cliente(r["nome"])].append(r)
    linhas = []
    for membros in sorted((m for m in grupos.values() if len(m) > 1), key=lambda m: -sum(x["processos"] for x in m)):
        total = sum(x["processos"] for x in membros)
        for x in sorted(membros, key=lambda x: -x["processos"]):
            linhas.append([membros[0]["nome"] if x is membros[0] else "", x["nome"], x["codigo"], x["processos"], total])
    abas.append(("Clientes duplicados",
                 "O mesmo cliente com mais de um cadastro (nomes quase iguais, códigos diferentes). Unifique no ProJuris para o cliente aparecer numa linha só.",
                 ["Cliente (grupo)", "Nome cadastrado", "Código da pessoa no ProJuris", "Processos neste cadastro", "Processos do grupo"],
                 linhas))

    linhas = [[r["identificador"], r["numero_cnj"], r["cliente"], limpar(r["assunto"]), r["valor"],
               "valor de preenchimento (até R$ 1)" if r["valor"] <= 1 else "valor acima de R$ 1 bilhão (provável erro de digitação)"]
              for r in dados["valores"]]
    abas.append(("Valor da causa suspeito",
                 "Valores que não podem ser o valor real da causa. Corrija ou apague o valor no ProJuris.",
                 ["Identificador", "Processo (CNJ)", "Cliente", "Assunto", "Valor cadastrado (R$)", "Problema"],
                 linhas))

    linhas = [[r["identificador"], r["numero_cnj"], r["cliente"], limpar(r["assunto"]), r["justica"], r["orgao"],
               estimar_area(r["justica"], r["orgao"], r["assunto"]) or "—", _br(r["data_cadastro"])]
              for r in dados["sem_area"]]
    abas.append(("Processos sem área",
                 "Processos não arquivados sem a área do direito. O painel estima a área (coluna G); confirme e preencha no ProJuris.",
                 ["Identificador", "Processo (CNJ)", "Cliente", "Assunto", "Justiça", "Órgão", "Área sugerida", "Cadastrado em"],
                 linhas))

    linhas = [[r["identificador"], r["numero_cnj"], r["cliente"], limpar(r["assunto"]), r["situacao"], _br(r["data_cadastro"])]
              for r in dados["sem_polo"]]
    abas.append(("Processos sem polo",
                 "Processos em que não está marcado se o cliente é autor ou réu. Marque o envolvimento do cliente no ProJuris.",
                 ["Identificador", "Processo (CNJ)", "Cliente", "Assunto", "Situação", "Cadastrado em"],
                 linhas))

    familias = defaultdict(list)
    for r in dados["tipos_tarefa"]:
        familias[chave_familia_tipo(r["tipo"])].append(r)
    linhas = []
    for membros in sorted((m for m in familias.values() if len(m) > 1), key=lambda m: -sum(x["tarefas"] for x in m)):
        total = sum(x["tarefas"] for x in membros)
        ordenados = sorted(membros, key=lambda x: -x["tarefas"])
        for j, x in enumerate(ordenados):
            # entre aspas para os espaços sobrando ficarem visíveis
            linhas.append([limpar(ordenados[0]["tipo"]) if j == 0 else "", f'"{x["tipo"]}"', x["tarefas"], total])
    abas.append(("Tipos de tarefa parecidos",
                 "Tipos de tarefa que são o mesmo com grafia diferente (espaço sobrando, maiúscula, singular/plural, prazo no nome). "
                 "O painel já soma por família; padronizar a lista de tipos no ProJuris evita novos duplicados.",
                 ["Família", "Tipo como está cadastrado", "Tarefas", "Tarefas da família"],
                 linhas))

    linhas = [[r["identificador"], limpar(r["tipo"]), limpar(r["titulo"]), r["responsaveis"], _br(r["data_prevista"]), r["numero_processo"]]
              for r in dados["concluidas_sem_data"]]
    abas.append(("Concluídas sem data",
                 "Tarefas concluídas sem a data de conclusão. Sem essa data, o tempo médio para concluir fica incompleto.",
                 ["Tarefa", "Tipo", "Título", "Responsáveis", "Data prevista", "Processo"],
                 linhas))
    return abas


FONTE = "Arial"
COR_TITULO = PatternFill("solid", fgColor="1F1D1A")
COR_CABECALHO = PatternFill("solid", fgColor="EAB308")


def montar_planilha(dados: dict[str, list[dict]], caminho: str | Path, hoje: date | None = None) -> Path:
    hoje = hoje or date.today()
    abas = preparar(dados, hoje)
    wb = Workbook()
    resumo = wb.active
    resumo.title = "Resumo"
    resumo["A1"] = "O que arrumar no ProJuris"
    resumo["A1"].font = Font(name=FONTE, bold=True, size=14)
    resumo["A2"] = f"Gerado em {hoje.strftime('%d/%m/%Y')} a partir dos dados sincronizados do ProJuris. Cada aba é uma lista de trabalho."
    resumo["A2"].font = Font(name=FONTE, italic=True, size=10, color="666666")
    for c, titulo in enumerate(["Lista", "Itens", "O que fazer"], start=1):
        cel = resumo.cell(row=4, column=c, value=titulo)
        cel.font = Font(name=FONTE, bold=True)
        cel.fill = COR_CABECALHO

    for i, (nome, explicacao, cabecalho, linhas) in enumerate(abas):
        ws = wb.create_sheet(nome[:31])
        ws["A1"] = explicacao
        ws["A1"].font = Font(name=FONTE, italic=True, size=10)
        ws["A1"].alignment = Alignment(wrap_text=True, vertical="top")
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(cabecalho))
        ws.row_dimensions[1].height = 32
        for c, titulo in enumerate(cabecalho, start=1):
            cel = ws.cell(row=2, column=c, value=titulo)
            cel.font = Font(name=FONTE, bold=True)
            cel.fill = COR_CABECALHO
            cel.alignment = Alignment(wrap_text=True, vertical="center")
        for r, linha in enumerate(linhas, start=3):
            for c, valor in enumerate(linha, start=1):
                cel = ws.cell(row=r, column=c, value=valor)
                cel.font = Font(name=FONTE, size=10)
                if isinstance(valor, float):
                    cel.number_format = '#,##0.00'
                elif isinstance(valor, int):
                    cel.number_format = '#,##0'
        ws.freeze_panes = "A3"
        ws.auto_filter.ref = f"A2:{get_column_letter(len(cabecalho))}{max(2, len(linhas) + 2)}"
        for c, titulo in enumerate(cabecalho, start=1):
            maior = max([len(str(titulo))] + [len(str(l[c - 1] or "")) for l in linhas[:300]])
            ws.column_dimensions[get_column_letter(c)].width = min(60, max(12, maior + 2))

        linha_resumo = 5 + i
        resumo.cell(row=linha_resumo, column=1, value=nome).font = Font(name=FONTE)
        # Contagem por fórmula: acompanha se alguém apagar linhas já resolvidas
        cel = resumo.cell(row=linha_resumo, column=2, value=f"=MAX(0,COUNTA('{ws.title}'!A:A)-2)")
        cel.font = Font(name=FONTE)
        cel.number_format = "#,##0"
        cel = resumo.cell(row=linha_resumo, column=3, value=explicacao)
        cel.font = Font(name=FONTE, size=10)
        cel.alignment = Alignment(wrap_text=True, vertical="top")
    resumo.column_dimensions["A"].width = 28
    resumo.column_dimensions["B"].width = 10
    resumo.column_dimensions["C"].width = 110
    caminho = Path(caminho)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    wb.save(caminho)
    return caminho


def main():
    from app.config import settings
    from app.projuris import banco
    saida = sys.argv[1] if len(sys.argv) > 1 else "data/qualidade_projuris.xlsx"
    with banco.conectar(settings.NEON_DATABASE_URL) as con:
        dados = coletar(con)
    caminho = montar_planilha(dados, saida)
    print(f"Planilha gerada: {caminho}")
    for nome, _, _, linhas in preparar(dados):
        print(f"  {nome}: {len(linhas)} item(ns)")


if __name__ == "__main__":
    main()
