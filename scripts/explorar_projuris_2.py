"""
Exploração da API do ProJuris — rodada 2 (somente CONSULTAS).

Descobre:
  A) quais campos de filtro cada consulta aceita (enviando um campo inexistente,
     a API costuma responder com a lista dos campos válidos);
  B) como pedir a próxima página (cursor) e quantos registros por página;
  C) onde buscar os dados completos de UM processo (área, valor da causa,
     distribuição, comarca...), que não vêm na listagem resumida.

Salva tudo em data/projuris_explorar/ (ignorada pelo git). Nunca mostra o token.
Uso (na pasta C:\\projetos):   python scripts\\explorar_projuris_2.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from testar_projuris import ler_env, pedir_token  # noqa: E402
from explorar_projuris import PASTA_PROJETO, PASTA_SAIDA, chamar, salvar  # noqa: E402


def contar(texto, chave_lista):
    try:
        dados = json.loads(texto)
    except ValueError:
        return "?"
    if isinstance(dados, dict):
        lista = dados.get(chave_lista)
        cursor = dados.get("proximoCursor")
        return f"{len(lista) if isinstance(lista, list) else '-'} itens, cursor={'sim' if cursor else 'não'}"
    return type(dados).__name__


def main():
    os.makedirs(PASTA_SAIDA, exist_ok=True)
    env = ler_env(os.path.join(PASTA_PROJETO, ".env"))
    _, token = pedir_token(env.get("PROJURIS_CLIENT_ID", ""), env.get("PROJURIS_CLIENT_SECRET", ""))
    if not token:
        sys.exit("Não foi possível autenticar.")
    cab = {"Authorization": f"{token.get('token_type', 'Bearer')} {token['access_token']}", "Accept": "application/json"}

    # Um processo e um cursor reais, tirados da rodada 1.
    with open(os.path.join(PASTA_SAIDA, "processo_keyset_post.txt"), encoding="utf-8") as f:
        rodada1 = json.loads(f.read().split("\n", 1)[1])
    cursor_proc = rodada1["proximoCursor"]
    codigo = rodada1["processoConsultaResumoWs"][0]["codigoProcesso"]

    print("A) Campos de filtro aceitos (erro proposital)")
    invalido = {"campoQueNaoExisteXyz": 1}
    for nome, caminho in [
        ("filtros_processo_keyset", "/v2/processo/consulta-keyset"),
        ("filtros_tarefa_keyset", "/v2/tarefa/consulta-keyset"),
        ("filtros_andamento_geral", "/andamento/consulta-geral"),
    ]:
        status, texto = chamar(caminho, cab, "POST", None, invalido)
        salvar(nome, status, texto)

    print("\nB) Paginação (processos)")
    testes = [
        ("pag_cursor_query", {"cursor": cursor_proc}, {}),
        ("pag_proximoCursor_query", {"proximoCursor": cursor_proc}, {}),
        ("pag_cursor_corpo", None, {"cursor": cursor_proc}),
        ("pag_proximoCursor_corpo", None, {"proximoCursor": cursor_proc}),
        ("pag_tamanho_quantidadeRegistros", {"quantidadeRegistros": 5}, {}),
        ("pag_tamanho_tamanhoPagina", {"tamanhoPagina": 5}, {}),
        ("pag_tamanho_limite", {"limite": 5}, {}),
        ("pag_tamanho_size", {"size": 5}, {}),
        ("pag_tamanho_maxResults", {"max-results": 5}, {}),
        ("pag_tamanho_qtd", {"qtd": 5}, {}),
    ]
    for nome, params, corpo in testes:
        status, texto = chamar("/v2/processo/consulta-keyset", cab, "POST", params, corpo)
        with open(os.path.join(PASTA_SAIDA, nome + ".txt"), "w", encoding="utf-8") as f:
            f.write(f"STATUS {status}\n{texto[:20000]}")
        primeiro = ""
        try:
            primeiro = json.loads(texto)["processoConsultaResumoWs"][0]["identificador"]
        except Exception:
            pass
        print(f"   {nome:35s} {status} — {contar(texto, 'processoConsultaResumoWs')} — 1º: {primeiro}")

    print(f"\nC) Dados completos de um processo (código {codigo})")
    for nome, metodo, caminho, corpo in [
        ("det_processo_codigo", "GET", f"/processo/{codigo}", None),
        ("det_processo_consulta_codigo", "GET", f"/processo/consulta/{codigo}", None),
        ("det_v2_processo_codigo", "GET", f"/v2/processo/{codigo}", None),
        ("det_processo_completa_post", "POST", "/processo/consulta-completa", {"codigoProcesso": codigo}),
        ("det_processo_completa_get", "GET", f"/processo/consulta-completa/{codigo}", None),
        ("det_processo_andamentos", "GET", f"/processo/{codigo}/andamento/consulta", None),
    ]:
        status, texto = chamar(caminho, cab, metodo, None, corpo)
        salvar(nome, status, texto)

    print(f"\nPronto. Resultados em: {PASTA_SAIDA}")


if __name__ == "__main__":
    main()
