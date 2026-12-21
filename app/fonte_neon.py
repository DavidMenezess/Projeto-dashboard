"""
fonte_neon.py
Monta, a partir das tabelas do Neon (dados vindos da API do ProJuris), as mesmas
"planilhas" que o escritório exportava do ProJuris — mesmas colunas e mesmos
formatos — e as registra como fontes virtuais no data_processor. Assim toda a
lógica de cálculo do painel (data_processor.py) continua igual.

Nomes registrados (usar no lugar dos caminhos de arquivo):
  FONTE_TAREFAS, FONTE_PROCESSOS, FONTE_PARADOS, FONTE_ANDAMENTOS, FONTE_DECISOES
"""
import json
import re
from datetime import date, datetime, timedelta

import pandas as pd

from app import data_processor as dp

FONTE_TAREFAS = "neon:tarefas"
FONTE_PROCESSOS = "neon:processos"
FONTE_PARADOS = "neon:processos_parados"
FONTE_ANDAMENTOS = "neon:andamentos"
FONTE_DECISOES = "neon:decisoes_favoraveis"
FONTE_TAREFAS_ANO = "neon:tarefas_ano"

DIAS_SEM_MOVIMENTACAO = 90
SITUACOES_FINALIZADAS = {"arquivado", "encerrado", "substabelecido", "baixado"}

# Nomes curtos para caber nos gráficos e tabelas
JUSTICA_CURTA = {"Justiça dos Estados e do Distrito Federal e Territórios": "Justiça Estadual"}

INSTANCIAS = {"PRIMEIRA_INSTANCIA": "1º Instância", "SEGUNDA_INSTANCIA": "2º Instância",
              "TERCEIRA_INSTANCIA": "Tribunais Superiores"}

# Estado pelo número CNJ (o cadastro da API não traz estado/cidade preenchidos).
UF_TRIBUNAL_ESTADUAL = {
    "01": "Acre", "02": "Alagoas", "03": "Amapá", "04": "Amazonas", "05": "Bahia", "06": "Ceará",
    "07": "Distrito Federal", "08": "Espírito Santo", "09": "Goiás", "10": "Maranhão", "11": "Mato Grosso",
    "12": "Mato Grosso do Sul", "13": "Minas Gerais", "14": "Pará", "15": "Paraíba", "16": "Paraná",
    "17": "Pernambuco", "18": "Piauí", "19": "Rio de Janeiro", "20": "Rio Grande do Norte",
    "21": "Rio Grande do Sul", "22": "Rondônia", "23": "Roraima", "24": "Santa Catarina", "25": "Sergipe",
    "26": "São Paulo", "27": "Tocantins",
}
UF_TRT = {
    "01": "Rio de Janeiro", "02": "São Paulo", "03": "Minas Gerais", "04": "Rio Grande do Sul", "05": "Bahia",
    "06": "Pernambuco", "07": "Ceará", "08": "Pará", "09": "Paraná", "10": "Distrito Federal", "11": "Amazonas",
    "12": "Santa Catarina", "13": "Paraíba", "14": "Rondônia", "15": "São Paulo", "16": "Maranhão",
    "17": "Espírito Santo", "18": "Goiás", "19": "Alagoas", "20": "Sergipe", "21": "Rio Grande do Norte",
    "22": "Piauí", "23": "Mato Grosso", "24": "Mato Grosso do Sul",
}
SECAO_JF = {"34": "Distrito Federal", "37": "Maranhão", "39": "Pará", "40": "Piauí"}
CNJ = re.compile(r"^\s*\d{7}-\d{2}\.\d{4}\.(\d)\.(\d{2})\.(\d{4})\s*$")


ORGAO_ESTADO_CIDADE = re.compile(r"-\s*([^-/]+?)\s*/\s*([^/]+?)\s*$")


def estado_cidade_pelo_orgao(orgao):
    """O ProJuris termina o nome do órgão com 'Estado/Cidade'
    (ex: 'TJ-MA - Tribunal De Justiça Do Maranhão - Maranhão/São Luís')."""
    m = ORGAO_ESTADO_CIDADE.search(str(orgao or ""))
    return (m.group(1), m.group(2)) if m else (None, None)


def estado_pelo_cnj(numero):
    m = CNJ.match(str(numero or ""))
    if not m:
        return None
    justica, tribunal, origem = m.groups()
    if justica == "8":
        return UF_TRIBUNAL_ESTADUAL.get(tribunal)
    if justica == "5":
        return UF_TRT.get(tribunal)
    if justica == "4":
        return SECAO_JF.get(origem[:2])
    return None


def _br(d):
    """date -> 'dd/mm/aaaa' (formato das planilhas do ProJuris)."""
    return d.strftime("%d/%m/%Y") if isinstance(d, (date, datetime)) else None


def _iso(d):
    return d.strftime("%Y-%m-%d") if isinstance(d, (date, datetime)) else None


def _json(v):
    if v is None:
        return None
    return v if isinstance(v, (dict, list)) else json.loads(v)


def _partes_formatadas(proc: dict) -> tuple[str | None, str | None, str | None]:
    """Devolve (Cliente, Partes ativas, Partes passivas) no formato das planilhas:
    'NOME (Papel)' e, nas partes, 'NOME (Papel - Cliente)' para quem o escritório representa."""
    dados = _json(proc.get("dados")) or {}
    envolvidos = dados.get("processoEnvolvidoSimplificadoWs") or []
    papel_cliente = proc.get("envolvimento_cliente") or "Cliente"
    resumo = _json(proc.get("resumo")) or {}
    papel_contrario = resumo.get("envolvimentoEnvolvido")

    clientes, ativas, passivas = [], [], []
    for e in envolvidos:
        nome = (e.get("nomePessoaEnvolvido") or "").strip()
        if not nome:
            continue
        lado = e.get("participacao")
        if e.get("flagCliente"):
            clientes.append(f"{nome} ({papel_cliente})")
            rotulo = f"{nome} ({papel_cliente} - Cliente)"
        else:
            rotulo = f"{nome} ({papel_contrario or ('Parte ativa' if lado == 'PARTE_ATIVA' else 'Parte passiva')})"
        if lado == "PARTE_ATIVA":
            ativas.append(rotulo)
        elif lado == "PARTE_PASSIVA":
            passivas.append(rotulo)
    if not clientes and proc.get("cliente"):
        clientes.append(f"{proc['cliente']} ({papel_cliente})")
    juntar = lambda xs: " | ".join(dict.fromkeys(xs)) or None  # noqa: E731
    return (", ".join(dict.fromkeys(clientes)) or None), juntar(ativas), juntar(passivas)


# ------------------------------------------------------------------ montagem (funções puras)
def montar_processos(processos: list[dict], ultimo_andamento: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Devolve (planilha Processos, relatório Processos Parados)."""
    linhas, parados = [], []
    for p in processos:
        cliente, ativas, passivas = _partes_formatadas(p)
        cnj = p.get("numero_cnj")
        ultimo = ultimo_andamento.get(p["codigo_processo"])
        estado_orgao, cidade_orgao = estado_cidade_pelo_orgao(p.get("orgao"))
        estado = p.get("estado") or estado_orgao or estado_pelo_cnj(cnj)
        cidade = p.get("cidade") or cidade_orgao
        linhas.append({
            "Identificador": p["identificador"],
            "Status": "Habilitado",
            "Assunto": p.get("assunto"),
            "Situação": p.get("situacao"),
            "Área": p.get("area"),
            "Fase": p.get("fase"),
            "Justiça": JUSTICA_CURTA.get(p.get("justica"), p.get("justica")),
            "Instância": INSTANCIAS.get(p.get("instancia"), p.get("instancia")),
            "Órgao": p.get("orgao"),
            "Número CNJ": cnj,
            "Data distribuição": pd.Timestamp(p["data_distribuicao"]) if p.get("data_distribuicao") else pd.NaT,
            "Data inclusão": pd.Timestamp(p["data_cadastro"]) if p.get("data_cadastro") else pd.NaT,
            "Data arquivamento": pd.Timestamp(p["data_arquivamento"]) if p.get("data_arquivamento") else pd.NaT,
            "Data encerramento": pd.Timestamp(p["data_encerramento"]) if p.get("data_encerramento") else pd.NaT,
            "Valor ação": float(p["valor_acao"]) if p.get("valor_acao") is not None else float("nan"),
            "Data dos últimos andamentos": _br(ultimo),
            "Responsáveis": p.get("responsaveis"),
            "Cliente": cliente,
            "Partes ativas": ativas,
            "Partes passivas": passivas,
            "Estado": estado,
            "Cidade": cidade,
        })
        # O relatório "Processos parados" do ProJuris usava o filtro "Dias sem movimentação: 90"
        # (qualquer situação): entra quem não tem andamento há 90 dias ou mais, ou nunca teve.
        if ultimo is not None and (date.today() - ultimo).days < DIAS_SEM_MOVIMENTACAO:
            continue
        # Processo arquivado, encerrado ou substabelecido não está "parado": já terminou para o escritório.
        if (p.get("situacao") or "").strip().lower() in SITUACOES_FINALIZADAS:
            continue
        parados.append({
            "Situação processo": p.get("situacao"),
            "Identificador do processo": p["identificador"],
            "Assunto": p.get("assunto"),
            "Numero processo": cnj or p.get("numero_processo"),
            "Orgão": p.get("orgao"),
            "Área": p.get("area"),
            "Fase": p.get("fase"),
            "Data último movimento": _iso(ultimo),
            "Usuários responsáveis": p.get("responsaveis"),
            "Envolvidos cliente": cliente.replace(" (", "(") if cliente else None,
            "Data distribuição": _iso(p.get("data_distribuicao")),
        })
    return pd.DataFrame(linhas), pd.DataFrame(parados)


def montar_tarefas(tarefas: list[dict], processos_por_ident: dict, partes_por_ident: dict) -> pd.DataFrame:
    processos_por_cnj = {}
    for p in processos_por_ident.values():
        for numero in (p.get("numero_cnj"), p.get("numero_processo")):
            if numero:
                processos_por_cnj.setdefault(numero, p)
    linhas = []
    for t in tarefas:
        vinculos = _json(t.get("vinculos")) or []
        dados = _json(t.get("dados")) or {}
        vin_proc = next((v for v in vinculos if v.get("chaveModulo") == "processo"), None)
        vin_atend = next((v for v in vinculos if v.get("chaveModulo") == "atendimento"), None)
        proc = processos_por_ident.get(vin_proc.get("identificadorModulo")) if vin_proc else None
        if proc is None and not vin_atend:
            # Tarefa criada a partir de uma intimação: o vínculo é a intimação, mas ela
            # traz o número do processo — a planilha do ProJuris mostra o processo.
            numero = t.get("numero_processo") or next((v.get("numeroProcesso") for v in vinculos if v.get("numeroProcesso")), None)
            proc = processos_por_cnj.get(numero)
        if proc is not None:
            modulo, ident_modulo, vin_proc = "Processo", proc["identificador"], vin_proc or {}
        elif vin_atend:
            modulo, ident_modulo = "Atendimento", vin_atend.get("identificadorModulo")
        else:
            modulo, ident_modulo = None, None
        ativas, passivas = partes_por_ident.get(ident_modulo, (None, None)) if proc is not None else (None, None)
        criador = next((o.get("usuario", {}).get("nomeCompleto") for o in dados.get("operacoesAuditoria") or []
                        if o.get("tipo") == "INCLUSAO"), None)
        clientes_atend = None
        if vin_atend:
            clientes_atend = vin_atend.get("clienteAtendimento")
        linhas.append({
            "Identificador da tarefa": t["identificador"],
            "Tipo de tarefa": t.get("tipo"),
            "Título": t.get("titulo"),
            "Data de criação": _br(t["data_criacao"] - timedelta(hours=3) if t.get("data_criacao") else None),
            "Data prevista": _br(t.get("data_prevista")),
            "Data fatal": _br(t.get("data_fatal")),
            "Data da conclusão": _br(t.get("data_conclusao")),
            "Situação": t.get("situacao"),
            "Descrição da tarefa": t.get("descricao"),
            # A API separa vários responsáveis com vírgula; a planilha usava " | " (o cálculo depende disso)
            "Responsáveis da tarefa": " | ".join(x.strip() for x in t["responsaveis"].split(",") if x.strip())
            if t.get("responsaveis") else None,
            "Grupos de trabalho": dados.get("gruposResponsaveis"),
            "Criada por": criador,
            "Concluída por": t.get("concluida_por"),
            "Módulo": modulo,
            "Identificador do módulo": ident_modulo,
            "Assunto": proc.get("assunto") if proc else None,
            "Situação do processo": proc.get("situacao") if proc else None,
            "Instância": INSTANCIAS.get(proc.get("instancia"), proc.get("instancia")) if proc else None,
            "Fase": proc.get("fase") if proc else None,
            "Envolvidos do processo (partes ativas)": ativas,
            "Envolvidos do processo (partes passivas)": passivas,
            "Envolvidos do atendimento (clientes)": clientes_atend,
            "Envolvidos do atendimento (contrários)": vin_atend.get("contrarioAtendimento") if vin_atend else None,
            "Número do processo": t.get("numero_processo") or (proc.get("numero_cnj") if proc else None),
            "Órgão": proc.get("orgao") if proc else None,
        })
    return pd.DataFrame(linhas)


def montar_andamentos(andamentos: list[dict], processos_por_codigo: dict) -> pd.DataFrame:
    linhas = []
    for a in andamentos:
        proc = processos_por_codigo.get(a.get("codigo_processo"))
        envolvidos = None
        if proc:
            dados = _json(proc.get("dados")) or {}
            envolvidos = ", ".join(e.get("nomePessoaEnvolvido") for e in dados.get("processoEnvolvidoSimplificadoWs") or []
                                   if e.get("nomePessoaEnvolvido")) or None
        linhas.append({
            "Data": _br(a.get("data_andamento")),
            "Hora": None,
            "Tipo de Andamento": a.get("tipo"),
            "Descrição": a.get("descricao"),
            "Responsáveis": a.get("responsaveis"),
            "Cadastrado por": None,
            "Origem (Processo / Atendimento)": "Processo" if proc else "Atendimento",
            "Identificador": proc["identificador"] if proc else a.get("identificador"),
            "Envolvidos": envolvidos,
            "Numeração Padrão CNJ": proc.get("numero_cnj") if proc else None,
        })
    return pd.DataFrame(linhas)


def montar_decisoes(decisoes: list[dict]) -> pd.DataFrame:
    return pd.DataFrame([{
        "Data": _br(d.get("data_decisao")),
        "Número CNJ": d.get("numero_cnj"),
        "Identificador": d.get("identificador"),
        "Cliente": d.get("cliente"),
        "Parte contrária": d.get("parte_contraria"),
        "Órgão": d.get("orgao"),
        "Classificação": d.get("classificacao"),
        "Resumo da decisão": d.get("resumo"),
        "Fonte": d.get("fonte"),
    } for d in decisoes], columns=["Data", "Número CNJ", "Identificador", "Cliente", "Parte contrária", "Órgão",
                                   "Classificação", "Resumo da decisão", "Fonte"])


def registrar(processos, tarefas, andamentos, decisoes, ultimo_andamento):
    """Monta as 5 planilhas virtuais e registra no data_processor."""
    por_ident = {p["identificador"]: p for p in processos}
    por_codigo = {p["codigo_processo"]: p for p in processos}
    df_proc, df_parados = montar_processos(processos, ultimo_andamento)
    partes = {r["Identificador"]: (r["Partes ativas"], r["Partes passivas"]) for r in df_proc.to_dict("records")}
    dp.registrar_fonte_virtual(FONTE_PROCESSOS, df_proc)
    dp.registrar_fonte_virtual(FONTE_PARADOS, df_parados)
    dp.registrar_fonte_virtual(FONTE_TAREFAS, montar_tarefas(tarefas, por_ident, partes))
    dp.registrar_fonte_virtual(FONTE_ANDAMENTOS, montar_andamentos(andamentos, por_codigo))
    dp.registrar_fonte_virtual(FONTE_DECISOES, montar_decisoes(decisoes))


# ------------------------------------------------------------------ leitura do Neon
def _consultar(con, sql, params=None):
    with con.cursor() as cur:
        cur.execute(sql, params)
        colunas = [c.name for c in cur.description]
        return [dict(zip(colunas, linha)) for linha in cur.fetchall()]


def carregar_do_neon(con, ano_minimo_tarefas: int | None = None):
    """Lê as tabelas do Neon e registra as planilhas virtuais. Devolve contagens."""
    hoje = date.today()
    ano_min = ano_minimo_tarefas or (hoje.year - 1)
    processos = _consultar(con, "SELECT codigo_processo, identificador, numero_cnj, numero_processo, assunto, situacao, "
                                "area, fase, justica, instancia, orgao, tipo_processo, estado, cidade, cliente, "
                                "envolvimento_cliente, parte_contraria, responsaveis, valor_acao, data_cadastro, "
                                "data_distribuicao, data_arquivamento, data_encerramento, resumo, dados "
                                "FROM painel.processos")
    # Tarefas: do ano anterior em diante + todas as que ainda estão abertas (pendências).
    tarefas = _consultar(con, "SELECT * FROM painel.tarefas WHERE data_prevista >= %s OR "
                              "(situacao NOT IN ('Concluída com sucesso', 'Cancelado') AND coalesce(concluida, false) = false)",
                         (date(ano_min, 1, 1),))
    andamentos = _consultar(con, "SELECT codigo_andamento, identificador, codigo_processo, data_andamento, tipo, "
                                 "descricao, responsaveis FROM painel.andamentos WHERE data_andamento >= %s",
                            (date(ano_min, 1, 1),))
    ultimo = {r["codigo_processo"]: r["ultimo"] for r in _consultar(
        con, "SELECT codigo_processo, max(data_andamento) AS ultimo FROM painel.andamentos GROUP BY codigo_processo")}
    decisoes = _consultar(con, "SELECT * FROM painel.decisoes_favoraveis")
    registrar(processos, tarefas, andamentos, decisoes, ultimo)
    return {"processos": len(processos), "tarefas": len(tarefas), "andamentos": len(andamentos),
            "decisoes": len(decisoes)}


def carregar_tarefas_do_neon(con, ano_minimo_tarefas: int | None = None):
    """Versão leve de carregar_do_neon: só o que os recortes por período usam (tarefas + processos)."""
    ano_min = ano_minimo_tarefas or (date.today().year - 1)
    processos = _consultar(con, "SELECT codigo_processo, identificador, numero_cnj, numero_processo, assunto, situacao, "
                                "area, fase, instancia, orgao, cliente, envolvimento_cliente, resumo, dados "
                                "FROM painel.processos")
    tarefas = _consultar(con, "SELECT * FROM painel.tarefas WHERE data_prevista >= %s OR data_conclusao >= %s OR "
                              "(situacao NOT IN ('Concluída com sucesso', 'Cancelado') AND coalesce(concluida, false) = false)",
                         (date(ano_min, 1, 1), date(ano_min, 1, 1)))
    por_ident = {p["identificador"]: p for p in processos}
    partes = {}
    for p in processos:
        _, ativas, passivas = _partes_formatadas(p)
        partes[p["identificador"]] = (ativas, passivas)
    dp.registrar_fonte_virtual(FONTE_TAREFAS, montar_tarefas(tarefas, por_ident, partes))


# ------------------------------------------------------------------ lista revisada de decisões
def ler_planilha_decisoes(caminho: str) -> list[dict]:
    """Lê a planilha 'Decisões favoráveis (lista revisada)' e devolve linhas para a tabela."""
    linha = dp._localizar_linha_cabecalho(caminho, "Número CNJ", sheet_name="Decisões")
    df = dp._ler_excel(caminho, sheet_name="Decisões", header=linha or 0, dtype=str).fillna("")
    linhas = []
    for _, r in df.iterrows():
        texto_data = str(r.get("Data", "")).strip()
        data_decisao = pd.to_datetime(texto_data, format="%d/%m/%Y", errors="coerce")
        if pd.isna(data_decisao):
            data_decisao = pd.to_datetime(texto_data, errors="coerce")
        if not str(r.get("Número CNJ", "")).strip():
            continue
        linhas.append({
            "numero_cnj": str(r["Número CNJ"]).strip(),
            "classificacao": str(r.get("Classificação", "")).strip(),
            "data_decisao": data_decisao.date() if not pd.isna(data_decisao) else None,
            "identificador": str(r.get("Identificador", "")).strip() or None,
            "cliente": str(r.get("Cliente", "")).strip() or None,
            "parte_contraria": str(r.get("Parte contrária", "")).strip() or None,
            "orgao": str(r.get("Órgão", "")).strip() or None,
            "resumo": str(r.get("Resumo da decisão", "")).strip() or None,
            "fonte": str(r.get("Fonte", "")).strip() or None,
        })
    return linhas


def substituir_decisoes(con, linhas: list[dict], revisado_por: str | None = None) -> int:
    """Substitui toda a lista revisada pela nova (a planilha é sempre a lista completa)."""
    colunas = ["numero_cnj", "classificacao", "data_decisao", "identificador", "cliente", "parte_contraria",
               "orgao", "resumo", "fonte", "revisado_por"]
    with con.cursor() as cur:
        cur.execute("DELETE FROM painel.decisoes_favoraveis")
        cur.executemany(
            f"INSERT INTO painel.decisoes_favoraveis ({', '.join(colunas)}) VALUES ({', '.join('%(' + c + ')s' for c in colunas)})",
            [{**l, "revisado_por": revisado_por} for l in linhas])
    con.commit()
    return len(linhas)


def registrar_tarefas_do_ano(data_referencia=None) -> str:
    """Registra (e devolve o nome de) uma fonte só com as tarefas previstas para o ano corrente."""
    ano = (data_referencia or datetime.now()).year
    df = dp.FONTE_VIRTUAL[FONTE_TAREFAS]
    previstas = pd.to_datetime(df["Data prevista"], format="%d/%m/%Y", errors="coerce")
    dp.registrar_fonte_virtual(FONTE_TAREFAS_ANO, df[previstas.dt.year == ano].reset_index(drop=True))
    return FONTE_TAREFAS_ANO
