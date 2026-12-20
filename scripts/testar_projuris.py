"""
Teste de conexão com a API do ProJuris ADV.

Lê PROJURIS_CLIENT_ID e PROJURIS_CLIENT_SECRET do arquivo .env (na pasta do
projeto), pede um token (grant_type=client_credentials) e consulta o usuário
da integração. Nunca imprime o Client Secret nem o token.

Uso (na pasta C:\\projetos):   python scripts\\testar_projuris.py
"""
import base64
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

URL_TOKEN = "https://apigw.projurisadv.com.br/auth/token"
URL_SERVICOS = "https://api.projurisadv.com.br/adv-service"


def ler_env(caminho):
    valores = {}
    with open(caminho, encoding="utf-8-sig") as f:
        for linha in f:
            linha = linha.strip()
            if not linha or linha.startswith("#") or "=" not in linha:
                continue
            chave, valor = linha.split("=", 1)
            valores[chave.strip()] = valor.strip().strip('"').strip("'")
    return valores


def requisicao(url, dados=None, cabecalhos=None):
    corpo = urllib.parse.urlencode(dados).encode() if dados is not None else None
    req = urllib.request.Request(url, data=corpo, headers=cabecalhos or {}, method="POST" if corpo else "GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as erro:
        return erro.code, erro.read().decode("utf-8", errors="replace")


def pedir_token(client_id, client_secret):
    cab_form = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
    # Tentativa 1: credenciais no cabeçalho (Basic), forma mais comum do client_credentials.
    basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    status, texto = requisicao(URL_TOKEN, {"grant_type": "client_credentials"}, dict(cab_form, Authorization="Basic " + basic))
    if status == 200:
        return "cabeçalho Basic", json.loads(texto)
    # Tentativa 2: credenciais no corpo da requisição.
    status2, texto2 = requisicao(URL_TOKEN, {"grant_type": "client_credentials", "client_id": client_id, "client_secret": client_secret}, cab_form)
    if status2 == 200:
        return "corpo da requisição", json.loads(texto2)
    print(f"  Falhou nas duas formas. Status: {status} (Basic) e {status2} (corpo).")
    print("  Resposta do ProJuris (sem dados sensíveis):", texto2[:300])
    return None, None


def main():
    pasta = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = ler_env(os.path.join(pasta, ".env"))
    client_id = env.get("PROJURIS_CLIENT_ID", "")
    client_secret = env.get("PROJURIS_CLIENT_SECRET", "")
    if not client_id or not client_secret:
        sys.exit("PROJURIS_CLIENT_ID ou PROJURIS_CLIENT_SECRET não encontrados no .env")

    print("1) Pedindo token ao ProJuris...")
    forma, token = pedir_token(client_id, client_secret)
    if not token:
        sys.exit("   Não foi possível autenticar. Confira o Client Secret e se o usuário da integração está definido.")
    print(f"   OK — token recebido (forma: {forma}), válido por {token.get('expires_in', '?')} segundos.")

    print("2) Consultando o usuário da integração...")
    cab = {"Authorization": f"{token.get('token_type', 'Bearer')} {token['access_token']}", "Accept": "application/json"}
    status, texto = requisicao(URL_SERVICOS + "/usuario/dados-usuario-logado", cabecalhos=cab)
    if status == 200:
        try:
            dados = json.loads(texto)
            nome = dados.get("nome") or dados.get("nomeUsuario") or dados.get("login") or "(sem nome no retorno)"
            print(f"   OK — conectado como: {nome}")
            print("   Campos devolvidos:", ", ".join(list(dados.keys())[:25]))
        except ValueError:
            print("   OK — status 200 (resposta não é JSON):", texto[:200])
    else:
        print(f"   Status {status}. Resposta:", texto[:300])
    print("\nTeste concluído. Nenhuma senha, chave ou token foi exibido.")


if __name__ == "__main__":
    main()
