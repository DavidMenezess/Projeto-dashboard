"""
cache_memoria.py

Guarda em memória os números prontos do painel (painel.cache_painel), já em JSON
comprimido (gzip), para não ir ao Neon a cada tela aberta.

  - Uma única conexão reaproveitada (abrir conexão TLS com o Neon custa ~0,5 s).
  - A cada 30 s, no máximo, confere só a coluna gerado_em; baixa de novo apenas
    o que mudou (depois de um "calcular").
  - O JSON já vem comprimido do banco (coluna dados_gz) e vai assim para o
    navegador — sem converter em objetos Python e de volta (era a parte mais lenta).
  - ETag: se o navegador já tem a versão atual, a resposta é 304 (sem corpo).
"""
import gzip
import hashlib
import threading
import time

import psycopg

from app.config import settings

INTERVALO_CONFERENCIA = 30  # segundos

_trava = threading.Lock()
_conexao = None
_itens: dict[str, dict] = {}
_ultima_conferencia = 0.0


def _consultar(sql: str, parametros=()):
    """Executa na conexão reaproveitada; se o Neon a tiver derrubado (adormeceu), reconecta uma vez."""
    global _conexao
    for tentativa in (1, 2):
        try:
            if _conexao is None or _conexao.closed:
                _conexao = psycopg.connect(settings.NEON_DATABASE_URL, autocommit=True, connect_timeout=30)
            with _conexao.cursor() as cur:
                cur.execute(sql, parametros)
                return cur.fetchall()
        except psycopg.OperationalError:
            try:
                if _conexao is not None:
                    _conexao.close()
            except Exception:  # noqa: BLE001
                pass
            _conexao = None
            if tentativa == 2:
                raise


def _executar(sql: str, parametros=()):
    try:
        with _conexao.cursor() as cur:
            cur.execute(sql, parametros)
    except Exception:  # noqa: BLE001 — guardar a versão comprimida é só otimização
        pass


def bruto(item: dict) -> bytes:
    """JSON sem compressão — só para quem não aceita gzip (raro)."""
    return gzip.decompress(item["gzip"])


def atualizar(forcar: bool = False) -> None:
    global _ultima_conferencia
    with _trava:
        if not forcar and _itens and time.monotonic() - _ultima_conferencia < INTERVALO_CONFERENCIA:
            return
        versoes = dict(_consultar("SELECT chave, gerado_em FROM painel.cache_painel"))
        mudaram = [c for c, g in versoes.items() if c not in _itens or _itens[c]["gerado_em"] != g]
        if mudaram:
            # Baixa a versão comprimida (~590 KB no total, em vez de ~6 MB de JSON).
            linhas = _consultar(
                "SELECT chave, dados_gz, gerado_em FROM painel.cache_painel WHERE chave = ANY(%s)", (mudaram,))
            for chave, comprimido, gerado_em in linhas:
                if comprimido is None:
                    # Cálculo antigo, de antes da coluna dados_gz: comprime uma vez e guarda.
                    texto = _consultar("SELECT dados::text FROM painel.cache_painel WHERE chave = %s", (chave,))[0][0]
                    comprimido = gzip.compress(texto.encode("utf-8"), compresslevel=6)
                    _executar("UPDATE painel.cache_painel SET dados_gz = %s WHERE chave = %s AND gerado_em = %s",
                              (comprimido, chave, gerado_em))
                comprimido = bytes(comprimido)
                _itens[chave] = {
                    "gerado_em": gerado_em,
                    "etag": '"' + hashlib.md5(comprimido).hexdigest() + '"',
                    "gzip": comprimido,
                }
        for chave in [c for c in _itens if c not in versoes]:
            del _itens[chave]
        _ultima_conferencia = time.monotonic()


def obter(chave: str) -> dict | None:
    atualizar()
    return _itens.get(chave)


def invalidar() -> None:
    """Chamado depois do "calcular": a próxima leitura já busca os números novos."""
    global _ultima_conferencia
    _ultima_conferencia = 0.0
