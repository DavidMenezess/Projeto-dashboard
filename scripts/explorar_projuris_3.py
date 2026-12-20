"""
Exploração da API do ProJuris — rodada 3: CARGA COMPLETA de teste (somente CONSULTAS).

Baixa todos os processos (dados completos), todas as tarefas e os andamentos de
2026, medindo quantas chamadas e quanto tempo leva — para saber se a
sincronização cabe numa função da Vercel (limite de 300 s no plano grátis).
Salva em data/projuris_explorar/carga_*.json (pasta ignorada pelo git).

Uso (na pasta C:\\projetos):   python scripts\\explorar_projuris_3.py
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from testar_projuris import ler_env, pedir_token  # noqa: E402
from explorar_projuris import PASTA_PROJETO, PASTA_SAIDA, chamar  # noqa: E402

PAUSA = 0.2  # segundos entre chamadas (limite do ProJuris: 480 por minuto)


def json_ou_nada(texto):
    try:
        return json.loads(texto)
    except ValueError:
        return None


def descobrir_param_pagina(cab, caminho, chave_lista, corpo):
    """Para consultas sem cursor: testa nomes comuns de parâmetro de página."""
    _, base = chamar(caminho, cab, "POST", None, corpo)
    base = json_ou_nada(base) or {}
    lista = base.get(chave_lista) or []
    primeiro = lista[0].get("identificador") if lista else None
    print(f"   página padrão: {len(lista)} itens de {base.get('totalRegistros')}")
    for nome, valor in [("pagina", 2), ("pagina", 1), ("page", 1), ("numeroPagina", 2), ("paginaAtual", 2), ("offset", len(lista)), ("inicio", len(lista)), ("first", len(lista))]:
        time.sleep(PAUSA)
        _, texto = chamar(caminho, cab, "POST", {nome: valor}, corpo)
        dados = json_ou_nada(texto) or {}
        itens = dados.get(chave_lista) or []
        outro = itens[0].get("identificador") if itens else None
        if itens and outro != primeiro:
            print(f"   paginação encontrada: parâmetro '{nome}'={valor}")
            return nome, valor, len(lista)
    return None, None, len(lista)


def baixar_cursor(cab, caminho, chave_lista, rotulo):
    todos, cursor, chamadas, t0 = [], None, 0, time.time()
    while True:
        status, texto = chamar(caminho, cab, "POST", {"cursor": cursor} if cursor else None, {})
        chamadas += 1
        dados = json_ou_nada(texto)
        if status != 200 or not dados:
            print(f"   ERRO {status} na chamada {chamadas}: {texto[:150]}")
            break
        todos += dados.get(chave_lista) or []
        cursor = dados.get("proximoCursor")
        total = dados.get("totalRegistros")
        print(f"\r   {rotulo}: {len(todos)}/{total} ({chamadas} chamadas, {time.time()-t0:.0f}s)", end="", flush=True)
        if not cursor or not dados.get(chave_lista):
            break
        time.sleep(PAUSA)
    print()
    return todos, chamadas, time.time() - t0


def baixar_paginas(cab, caminho, chave_lista, corpo, rotulo):
    nome, valor_teste, tamanho = descobrir_param_pagina(cab, caminho, chave_lista, corpo)
    t0 = time.time()
    if not nome:
        print("   não achei parâmetro de página — fica só a primeira página.")
        _, texto = chamar(caminho, cab, "POST", None, corpo)
        dados = json_ou_nada(texto) or {}
        return dados.get(chave_lista) or [], 1, time.time() - t0
    # Descobre se a contagem começa em 0 ou 1 (ou se é deslocamento em registros).
    deslocamento = nome in ("offset", "inicio", "first")
    inicio = 0  # o ProJuris conta as páginas a partir de 0 (pagina=0 é a primeira)
    todos, chamadas, pos, vistos = [], 0, inicio, set()
    while True:
        _, texto = chamar(caminho, cab, "POST", {nome: pos}, corpo)
        chamadas += 1
        dados = json_ou_nada(texto) or {}
        itens = dados.get(chave_lista) or []
        novos = [i for i in itens if i.get("identificador") not in vistos]
        if not novos:
            break
        vistos.update(i.get("identificador") for i in novos)
        todos += novos
        print(f"\r   {rotulo}: {len(todos)}/{dados.get('totalRegistros')} ({chamadas} chamadas, {time.time()-t0:.0f}s)", end="", flush=True)
        pos += len(itens) if deslocamento else 1
        time.sleep(PAUSA)
        if chamadas > 400:
            break
    print()
    return todos, chamadas, time.time() - t0


def gravar(nome, dados):
    with open(os.path.join(PASTA_SAIDA, f"carga_{nome}.json"), "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False)


def main():
    os.makedirs(PASTA_SAIDA, exist_ok=True)
    env = ler_env(os.path.join(PASTA_PROJETO, ".env"))
    _, token = pedir_token(env.get("PROJURIS_CLIENT_ID", ""), env.get("PROJURIS_CLIENT_SECRET", ""))
    if not token:
        sys.exit("Não foi possível autenticar.")
    cab = {"Authorization": f"{token.get('token_type', 'Bearer')} {token['access_token']}", "Accept": "application/json"}
    resumo = []

    print("1) Processos — dados completos (/processo/consulta-completa)")
    itens, n, s = baixar_paginas(cab, "/processo/consulta-completa", "processoDadosComunsType", {}, "processos")
    gravar("processos_completos", itens); resumo.append(("processos completos", len(itens), n, s))

    print("2) Processos — listagem resumida com polo/cliente (/v2/processo/consulta-keyset)")
    itens, n, s = baixar_cursor(cab, "/v2/processo/consulta-keyset", "processoConsultaResumoWs", "processos")
    gravar("processos_resumo", itens); resumo.append(("processos resumo", len(itens), n, s))

    print("3) Tarefas (/v2/tarefa/consulta-keyset)")
    itens, n, s = baixar_cursor(cab, "/v2/tarefa/consulta-keyset", "tarefaConsultaWs", "tarefas")
    gravar("tarefas", itens); resumo.append(("tarefas", len(itens), n, s))

    print("4) Andamentos de 2026 (/andamento/consulta-geral)")
    filtro = {"dataInicioAndamento": "2026-01-01", "dataFimAndamento": "2026-12-31"}
    itens, n, s = baixar_paginas(cab, "/andamento/consulta-geral", "andamentoWs", filtro, "andamentos")
    gravar("andamentos_2026", itens); resumo.append(("andamentos 2026", len(itens), n, s))

    print("\nRESUMO")
    total_s = 0
    for nome, qtd, n, s in resumo:
        total_s += s
        print(f"   {nome:22s} {qtd:6d} registros  {n:4d} chamadas  {s:6.0f} s")
    print(f"   {'TOTAL':22s} {'':6s}             {total_s:6.0f} s")
    print(f"\nArquivos em: {PASTA_SAIDA}")


if __name__ == "__main__":
    main()
