"""
Exploração da API do ProJuris ADV (Fase 1 da migração Neon + Vercel).

Somente CONSULTAS (nada é criado, alterado ou apagado no ProJuris).
1. Pede o token (mesmas credenciais do .env usadas em testar_projuris.py).
2. Tenta baixar a descrição oficial da API (WADL / OpenAPI).
3. Chama os endpoints de processos, tarefas e andamentos com poucos registros.
4. Salva tudo em data/projuris_explorar/ (pasta ignorada pelo git).

Nunca imprime o Client Secret nem o token.
Uso (na pasta C:\\projetos):   python scripts\\explorar_projuris.py
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from testar_projuris import URL_SERVICOS, ler_env, pedir_token  # noqa: E402

PASTA_PROJETO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASTA_SAIDA = os.path.join(PASTA_PROJETO, "data", "projuris_explorar")


def chamar(caminho, cab, metodo="GET", params=None, corpo=None):
    url = URL_SERVICOS + caminho
    if params:
        url += "?" + urllib.parse.urlencode(params)
    dados = json.dumps(corpo).encode() if corpo is not None else None
    cabecalhos = dict(cab)
    if dados is not None:
        cabecalhos["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=dados, headers=cabecalhos, method=metodo)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as erro:
        return erro.code, erro.read().decode("utf-8", errors="replace")
    except Exception as erro:  # rede, timeout etc.
        return 0, f"{type(erro).__name__}: {erro}"


def estrutura(valor, nivel=0):
    """Descreve só os NOMES e TIPOS dos campos (sem os valores)."""
    if isinstance(valor, dict):
        return {k: estrutura(v, nivel + 1) for k, v in valor.items()}
    if isinstance(valor, list):
        return [estrutura(valor[0], nivel + 1)] if valor else []
    return type(valor).__name__


def salvar(nome, status, texto):
    with open(os.path.join(PASTA_SAIDA, nome + ".txt"), "w", encoding="utf-8") as f:
        f.write(f"STATUS {status}\n")
        f.write(texto[:300000])
    resumo = f"{status}"
    try:
        dados = json.loads(texto)
        with open(os.path.join(PASTA_SAIDA, nome + ".estrutura.json"), "w", encoding="utf-8") as f:
            json.dump(estrutura(dados), f, ensure_ascii=False, indent=2)
        if isinstance(dados, list):
            resumo += f" — lista com {len(dados)} itens"
        elif isinstance(dados, dict):
            resumo += " — campos: " + ", ".join(list(dados.keys())[:12])
    except ValueError:
        resumo += f" — {len(texto)} caracteres (não é JSON)"
    print(f"   {nome:45s} {resumo}"[:200])


def main():
    os.makedirs(PASTA_SAIDA, exist_ok=True)
    env = ler_env(os.path.join(PASTA_PROJETO, ".env"))
    forma, token = pedir_token(env.get("PROJURIS_CLIENT_ID", ""), env.get("PROJURIS_CLIENT_SECRET", ""))
    if not token:
        sys.exit("Não foi possível autenticar.")
    cab = {"Authorization": f"{token.get('token_type', 'Bearer')} {token['access_token']}", "Accept": "application/json"}
    print("Token OK. Explorando a API (somente consultas)...\n")

    print("1) Descrição oficial da API")
    for nome, caminho in [
        ("wadl", "/application.wadl"),
        ("wadl_detalhado", "/application.wadl?detail=true"),
        ("openapi_json", "/openapi.json"),
        ("swagger_json", "/swagger.json"),
        ("v2_api_docs", "/v2/api-docs"),
    ]:
        c = dict(cab, Accept="*/*")
        status, texto = chamar(caminho, c)
        salvar("doc_" + nome, status, texto)

    print("\n2) Processos")
    for nome, metodo, caminho, params, corpo in [
        ("processo_keyset_get", "GET", "/v2/processo/consulta-keyset", {"quantidade": 3}, None),
        ("processo_keyset_post", "POST", "/v2/processo/consulta-keyset", {"quantidade": 3}, {}),
        ("processo_keyset_habilitado", "GET", "/v2/processo/listagem-keyset-habilitado", None, None),
        ("processo_v2_consulta_get", "GET", "/v2/processo/consulta", {"quantidade": 3}, None),
        ("processo_v2_consulta_post", "POST", "/v2/processo/consulta", {"quantidade": 3}, {}),
    ]:
        status, texto = chamar(caminho, cab, metodo, params, corpo)
        salvar(nome, status, texto)

    print("\n3) Tarefas")
    for nome, metodo, caminho, params, corpo in [
        ("tarefa_keyset_get", "GET", "/v2/tarefa/consulta-keyset", {"quantidade": 3}, None),
        ("tarefa_keyset_post", "POST", "/v2/tarefa/consulta-keyset", {"quantidade": 3}, {}),
        ("tarefa_keyset_habilitado", "GET", "/v2/tarefa/listagem-keyset-habilitado", None, None),
        ("tarefa_paginacao_get", "GET", "/tarefa/consulta-com-paginacao", {"quantidade": 3}, None),
        ("tarefa_paginacao_post", "POST", "/tarefa/consulta-com-paginacao", {"quantidade": 3}, {}),
    ]:
        status, texto = chamar(caminho, cab, metodo, params, corpo)
        salvar(nome, status, texto)

    print("\n4) Andamentos")
    filtro = {"dataInicioAndamento": "2026-12-01", "dataFimAndamento": "2026-12-19"}
    for nome, metodo, caminho, params, corpo in [
        ("andamento_geral_post", "POST", "/andamento/consulta-geral", {"quantidade": 3}, filtro),
        ("andamento_geral_get", "GET", "/andamento/consulta-geral", dict(filtro, quantidade=3), None),
        ("processo_andamento_v2_get", "GET", "/v2/processo-andamento/consulta", {"quantidade": 3}, None),
        ("processo_andamento_v2_post", "POST", "/v2/processo-andamento/consulta", {"quantidade": 3}, {}),
    ]:
        status, texto = chamar(caminho, cab, metodo, params, corpo)
        salvar(nome, status, texto)

    print(f"\nPronto. Resultados em: {PASTA_SAIDA}")
    print("Nenhuma senha, chave ou token foi exibido ou salvo.")


if __name__ == "__main__":
    main()
