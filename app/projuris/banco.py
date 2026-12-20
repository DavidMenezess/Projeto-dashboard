"""
Gravação no Neon (Postgres) — upserts em lote no schema "painel".

A conexão vem da variável de ambiente NEON_DATABASE_URL (no PC: arquivo .env;
na Vercel: variável de ambiente do projeto). Nunca é impressa.
"""
from datetime import date, datetime, timezone

import psycopg

LOTE = 500

COLUNAS_PROCESSO = [
    "codigo_processo", "identificador", "numero_cnj", "numero_processo", "assunto", "situacao", "area", "fase",
    "justica", "instancia", "orgao", "orgao_julgador", "tipo_processo", "estado", "cidade", "cliente",
    "envolvimento_cliente", "parte_contraria", "partes_ativas", "partes_passivas", "responsaveis", "valor_acao",
    "data_cadastro", "data_distribuicao", "data_arquivamento", "data_encerramento", "fl_encerrado", "fl_parado",
    "data_ultima_modificacao", "resumo", "dados",
]
# Colunas que só existem nos dados completos — não são apagadas quando a atualização traz só o resumo.
COLUNAS_SO_DETALHE = {"situacao", "area", "fase", "justica", "tipo_processo", "estado", "cidade", "partes_ativas",
                      "partes_passivas", "valor_acao", "data_cadastro", "data_distribuicao", "data_arquivamento",
                      "data_encerramento", "dados"}
COLUNAS_TAREFA = [
    "identificador", "codigo_tarefa", "codigo_tarefa_evento", "tipo", "titulo", "descricao", "situacao", "concluida",
    "data_criacao", "data_prevista", "data_fatal", "data_conclusao", "responsaveis", "concluida_por",
    "numero_processo", "cliente", "vinculos", "dados",
]
COLUNAS_ANDAMENTO = ["codigo_andamento", "identificador", "codigo_processo", "data_andamento", "tipo", "descricao",
                     "responsaveis", "dados"]


def conectar(url: str):
    if not url:
        raise RuntimeError("NEON_DATABASE_URL não configurada.")
    return psycopg.connect(url, autocommit=False, connect_timeout=30)


def _upsert(con, tabela, colunas, chave, linhas, colunas_preservar=()):
    if not linhas:
        return 0
    jsonb = {"resumo", "dados", "vinculos"}
    valores = ", ".join(f"%({c})s::jsonb" if c in jsonb else f"%({c})s" for c in colunas)
    atualizar = ", ".join(
        f"{c} = COALESCE(EXCLUDED.{c}, {tabela}.{c})" if c in colunas_preservar else f"{c} = EXCLUDED.{c}"
        for c in colunas if c != chave
    )
    sql = (f"INSERT INTO {tabela} ({', '.join(colunas)}) VALUES ({valores}) "
           f"ON CONFLICT ({chave}) DO UPDATE SET {atualizar}, atualizado_em = now()")
    with con.cursor() as cur:
        for i in range(0, len(linhas), LOTE):
            cur.executemany(sql, [{c: l.get(c) for c in colunas} for l in linhas[i:i + LOTE]])
    return len(linhas)


def gravar_processos(con, linhas):
    n = _upsert(con, "painel.processos", COLUNAS_PROCESSO, "codigo_processo", linhas, COLUNAS_SO_DETALHE)
    com_detalhe = [l["codigo_processo"] for l in linhas if l.get("tem_detalhe")]
    if com_detalhe:
        with con.cursor() as cur:
            cur.execute("UPDATE painel.processos SET detalhe_atualizado_em = now() WHERE codigo_processo = ANY(%s)",
                        (com_detalhe,))
    return n


def gravar_tarefas(con, linhas):
    """Grava as tarefas e registra REMARCAÇÕES: tarefa ainda aberta cuja data prevista
    ou data fatal mudou desde a última sincronização."""
    remarcacoes = []
    with con.cursor() as cur:
        for i in range(0, len(linhas), 2000):
            lote = linhas[i:i + 2000]
            cur.execute(
                "SELECT identificador, data_prevista, data_fatal, concluida, situacao FROM painel.tarefas "
                "WHERE identificador = ANY(%s)", ([l["identificador"] for l in lote],))
            anteriores = {r[0]: r for r in cur.fetchall()}
            for l in lote:
                ant = anteriores.get(l["identificador"])
                if not ant:
                    continue
                _, prev_antes, fatal_antes, concluida_antes, situacao_antes = ant
                if concluida_antes or situacao_antes in ("Cancelado", "Concluída com sucesso"):
                    continue
                if prev_antes == l["data_prevista"] and fatal_antes == l["data_fatal"]:
                    continue
                dias = (l["data_prevista"] - prev_antes).days if (prev_antes and l["data_prevista"]) else None
                remarcacoes.append({
                    "identificador": l["identificador"],
                    "data_prevista_antes": prev_antes, "data_prevista_depois": l["data_prevista"],
                    "data_fatal_antes": fatal_antes, "data_fatal_depois": l["data_fatal"],
                    "fatal_mudou": fatal_antes != l["data_fatal"], "dias": dias,
                    "tipo": l["tipo"], "responsaveis": l["responsaveis"], "situacao": l["situacao"],
                    "titulo": l["titulo"], "processo": l["numero_processo"],
                })
    n = _upsert(con, "painel.tarefas", COLUNAS_TAREFA, "identificador", linhas)
    if remarcacoes:
        colunas = list(remarcacoes[0].keys())
        with con.cursor() as cur:
            cur.executemany(
                f"INSERT INTO painel.tarefas_remarcacoes ({', '.join(colunas)}) "
                f"VALUES ({', '.join('%(' + c + ')s' for c in colunas)})", remarcacoes)
    return n, len(remarcacoes)


def gravar_andamentos(con, linhas):
    return _upsert(con, "painel.andamentos", COLUNAS_ANDAMENTO, "codigo_andamento", linhas)


def registrar_etapa(con, etapa, sucesso, registros=None, mensagem=None, iniciado_em=None):
    with con.cursor() as cur:
        cur.execute(
            "INSERT INTO painel.sincronizacao (etapa, iniciado_em, concluido_em, sucesso, registros, mensagem) "
            "VALUES (%s, %s, now(), %s, %s, %s) ON CONFLICT (etapa) DO UPDATE SET iniciado_em = EXCLUDED.iniciado_em, "
            "concluido_em = now(), sucesso = EXCLUDED.sucesso, registros = EXCLUDED.registros, mensagem = EXCLUDED.mensagem",
            (etapa, iniciado_em or datetime.now(timezone.utc), sucesso, registros, (mensagem or "")[:500]))
    con.commit()
