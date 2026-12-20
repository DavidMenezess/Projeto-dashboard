"""
Cliente da API do ProJuris ADV (somente consultas).

- Token OAuth2 (client_credentials) com cache: vale 8 h, renovado sozinho.
- Duas formas de paginação usadas pela API:
    * cursor  (/v2/processo/consulta-keyset, /v2/tarefa/consulta-keyset)
    * pagina  (/processo/consulta-completa, /andamento/consulta-geral) — começa em 0
- Pausa entre chamadas para respeitar o limite de 480 chamadas/minuto.
- Nunca registra em log o Client Secret nem o token.
"""
import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request

URL_TOKEN = "https://apigw.projurisadv.com.br/auth/token"
URL_SERVICOS = "https://api.projurisadv.com.br/adv-service"
TAMANHO_PAGINA = 200
PAUSA_ENTRE_CHAMADAS = 0.15


class ErroProjuris(Exception):
    pass


class ClienteProjuris:
    def __init__(self, client_id: str, client_secret: str, timeout: int = 120):
        if not client_id or not client_secret:
            raise ErroProjuris("PROJURIS_CLIENT_ID / PROJURIS_CLIENT_SECRET não configurados.")
        self._client_id = client_id
        self._client_secret = client_secret
        self._timeout = timeout
        self._token = None
        self._token_expira = 0.0
        self.chamadas = 0

    # ---------- autenticação ----------
    def _obter_token(self) -> str:
        if self._token and time.time() < self._token_expira - 300:
            return self._token
        basic = base64.b64encode(f"{self._client_id}:{self._client_secret}".encode()).decode()
        corpo = urllib.parse.urlencode({"grant_type": "client_credentials"}).encode()
        req = urllib.request.Request(URL_TOKEN, data=corpo, method="POST", headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "Authorization": "Basic " + basic,
        })
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                dados = json.loads(resp.read().decode())
        except urllib.error.HTTPError as erro:
            raise ErroProjuris(f"Falha ao obter token do ProJuris (HTTP {erro.code}).") from None
        self._token = dados["access_token"]
        self._token_expira = time.time() + int(dados.get("expires_in", 3600))
        return self._token

    # ---------- chamada genérica ----------
    def get(self, caminho: str, params: dict | None = None):
        return self.post(caminho, params=params, metodo="GET")

    def post(self, caminho: str, corpo: dict | None = None, params: dict | None = None, tentativas: int = 3,
             metodo: str = "POST"):
        url = URL_SERVICOS + caminho + ("?" + urllib.parse.urlencode(params) if params else "")
        dados = json.dumps(corpo or {}).encode() if metodo == "POST" else None
        for tentativa in range(1, tentativas + 1):
            cabecalhos = {"Authorization": "Bearer " + self._obter_token(), "Accept": "application/json"}
            if dados is not None:
                cabecalhos["Content-Type"] = "application/json"
            req = urllib.request.Request(url, data=dados, method=metodo, headers=cabecalhos)
            try:
                self.chamadas += 1
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                    texto = resp.read().decode("utf-8", errors="replace")
                time.sleep(PAUSA_ENTRE_CHAMADAS)
                return json.loads(texto) if texto else {}
            except urllib.error.HTTPError as erro:
                if erro.code == 401 and tentativa < tentativas:
                    self._token = None  # token vencido: pede outro
                    continue
                if erro.code in (429, 500, 502, 503, 504) and tentativa < tentativas:
                    time.sleep(5 * tentativa)
                    continue
                raise ErroProjuris(f"ProJuris respondeu HTTP {erro.code} em {caminho}.") from None
            except (urllib.error.URLError, TimeoutError) as erro:
                if tentativa < tentativas:
                    time.sleep(5 * tentativa)
                    continue
                raise ErroProjuris(f"Falha de rede em {caminho}: {erro}") from None
        return {}

    # ---------- paginação ----------
    def listar_por_cursor(self, caminho: str, chave_lista: str, corpo: dict | None = None, progresso=None):
        cursor = None
        while True:
            resposta = self.post(caminho, corpo, {"cursor": cursor} if cursor else None)
            itens = resposta.get(chave_lista) or []
            if progresso:
                progresso(len(itens), resposta.get("totalRegistros"))
            yield from itens
            cursor = resposta.get("proximoCursor")
            if not cursor or not itens:
                break

    def listar_por_pagina(self, caminho: str, chave_lista: str, corpo: dict | None = None, progresso=None,
                          pagina_inicial: int = 0, max_paginas: int | None = None):
        pagina, lidas = pagina_inicial, 0
        while True:
            resposta = self.post(caminho, corpo, {"pagina": pagina})
            itens = resposta.get(chave_lista) or []
            if progresso:
                progresso(len(itens), resposta.get("totalRegistros"))
            yield from itens
            lidas += 1
            if len(itens) < TAMANHO_PAGINA or (max_paginas and lidas >= max_paginas):
                break
            pagina += 1

    # ---------- consultas usadas pelo painel ----------
    def processos_resumo(self, progresso=None):
        return self.listar_por_cursor("/v2/processo/consulta-keyset", "processoConsultaResumoWs", progresso=progresso)

    def processos_completos(self, progresso=None, pagina_inicial=0, max_paginas=None):
        return self.listar_por_pagina("/processo/consulta-completa", "processoDadosComunsType", progresso=progresso,
                                      pagina_inicial=pagina_inicial, max_paginas=max_paginas)

    def processo_detalhe(self, codigo_processo: int) -> dict:
        return self.get(f"/processo/{codigo_processo}")

    def tarefas(self, progresso=None):
        return self.listar_por_cursor("/v2/tarefa/consulta-keyset", "tarefaConsultaWs", progresso=progresso)

    def andamentos(self, data_inicio: str, data_fim: str, progresso=None):
        """Datas no formato AAAA-MM-DD (data do andamento)."""
        filtro = {"dataInicioAndamento": data_inicio, "dataFimAndamento": data_fim}
        return self.listar_por_pagina("/andamento/consulta-geral", "andamentoWs", filtro, progresso=progresso)
