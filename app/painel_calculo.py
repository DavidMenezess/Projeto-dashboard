"""
painel_calculo.py
Recalcula TODOS os números do painel a partir do Neon e guarda o resultado
pronto na tabela painel.cache_painel — assim as telas abrem na hora, sem
recalcular nada a cada acesso (importante na Vercel, onde cada acesso pode
cair numa função "fria").

Chamado ao fim de cada sincronização (cron diário e botão "Atualizar agora").
"""
import gzip
import json
import logging
from datetime import datetime, timezone

from app import data_processor as dp
from app import fonte_neon as fn
from app import refino
from app.projuris.mapeamento import FUSO_BRASILIA

logger = logging.getLogger("dashboard-api")

CHAVES = ("tarefas", "processos", "processos_parados", "clientes", "sentencas", "encerrados", "remarcacoes")


def _remarcacoes(con) -> dict:
    """Mesmo formato que processar_remarcacoes devolvia, agora a partir da tabela."""
    with con.cursor() as cur:
        cur.execute(
            "SELECT r.identificador, coalesce(r.tipo, t.tipo), coalesce(r.titulo, t.titulo), "
            "coalesce(r.responsaveis, t.responsaveis), coalesce(r.processo, t.numero_processo), "
            "coalesce(r.situacao, t.situacao), r.data_prevista_antes, r.data_prevista_depois, "
            "r.data_fatal_antes, r.data_fatal_depois, r.fatal_mudou, r.dias, r.detectado_em "
            "FROM painel.tarefas_remarcacoes r LEFT JOIN painel.tarefas t ON t.identificador = r.identificador "
            "ORDER BY r.detectado_em DESC, r.identificador")
        linhas = cur.fetchall()
    br = lambda d: d.strftime("%d/%m/%Y") if d else ""  # noqa: E731
    eventos = []
    for (ident, tipo, titulo, resp, proc, sit, pa, pd_, fa, fd, fatal_mudou, dias, detectado) in linhas:
        detectado_local = detectado.astimezone(FUSO_BRASILIA) if hasattr(detectado, "astimezone") else detectado
        eventos.append({
            "identificador": ident, "tipo": tipo or "", "titulo": (titulo or "")[:70],
            # " | " separa as pessoas — o painel conta cada responsável separadamente
            "responsavel": " | ".join(x.strip() for x in (resp or "").replace("|", ",").split(",") if x.strip()) or "Não atribuído",
            "processo": proc or "", "situacao": sit or "",
            "prevista_antes": br(pa), "prevista_depois": br(pd_), "fatal_antes": br(fa), "fatal_depois": br(fd),
            "fatal_mudou": bool(fatal_mudou), "dias": int(dias or 0),
            "detectado_em": br(detectado_local), "ano": detectado_local.year,
        })
    datas = sorted({e["detectado_em"] for e in eventos}, key=lambda d: datetime.strptime(d, "%d/%m/%Y"))
    return {
        "eventos": eventos,
        "total_eventos": len(eventos),
        "tarefas_remarcadas": len({e["identificador"] for e in eventos}),
        "planilhas_comparadas": None,
        "acompanhamento_desde": datas[0] if datas else None,
        "ultima_comparacao": datas[-1] if datas else None,
    }


def recalcular(con, data_referencia: datetime | None = None) -> dict:
    """Recalcula tudo e grava em painel.cache_painel. Cada bloco é independente:
    se um falhar, os outros são gravados e o bloco que falhou mantém o valor anterior."""
    contagens = fn.carregar_do_neon(con)
    resultados, erros = {}, {}
    tarefas_calc = [
        ("tarefas", lambda: dp.processar_tarefas(fn.FONTE_TAREFAS, data_referencia=data_referencia)),
        ("processos", lambda: dp.processar_processos(fn.FONTE_PROCESSOS)),
        ("processos_parados", lambda: dp.processar_processos_parados(fn.FONTE_PARADOS, data_referencia=data_referencia)),
        # Clientes: como na planilha antiga, só as tarefas do ano corrente (a fonte geral também
        # traz o ano anterior e as já agendadas para o próximo).
        ("clientes", lambda: dp.processar_clientes(fn.registrar_tarefas_do_ano(data_referencia), fn.FONTE_PARADOS,
                                                   fn.FONTE_PROCESSOS)),
        ("sentencas", lambda: dp.processar_decisoes(fn.FONTE_ANDAMENTOS, fn.FONTE_PROCESSOS, fn.FONTE_DECISOES,
                                                    data_referencia=data_referencia)),
        ("encerrados", lambda: dp.processar_encerrados(fn.FONTE_ANDAMENTOS, fn.FONTE_PROCESSOS,
                                                       data_referencia=data_referencia)),
        ("remarcacoes", lambda: _remarcacoes(con)),
    ]
    for chave, funcao in tarefas_calc:
        try:
            resultados[chave] = funcao()
        except Exception as erro:  # noqa: BLE001
            logger.exception("Falha ao calcular %s", chave)
            erros[chave] = f"{type(erro).__name__}: {erro}"
    try:
        refino.refinar(resultados, refino.ler_processos_brutos(con),
                       hoje=(data_referencia.date() if data_referencia else None))
    except Exception as erro:  # noqa: BLE001 — sem o refino os números continuam corretos, só menos padronizados
        logger.exception("Falha no refino dos dados")
        erros["refino"] = f"{type(erro).__name__}: {erro}"
    with con.cursor() as cur:
        for chave, dados in resultados.items():
            texto = json.dumps(dados, ensure_ascii=False, default=str)
            # dados_gz: o mesmo JSON já comprimido (~10x menor) — é o que a API baixa e entrega.
            cur.execute(
                "INSERT INTO painel.cache_painel (chave, dados, dados_gz, gerado_em) VALUES (%s, %s::jsonb, %s, now()) "
                "ON CONFLICT (chave) DO UPDATE SET dados = EXCLUDED.dados, dados_gz = EXCLUDED.dados_gz, gerado_em = now()",
                (chave, texto, gzip.compress(texto.encode("utf-8"), compresslevel=6)))
    con.commit()
    return {"calculados": list(resultados), "erros": erros, "fontes": contagens,
            "gerado_em": datetime.now(timezone.utc).isoformat()}


def ler_cache(con, chave: str):
    with con.cursor() as cur:
        cur.execute("SELECT dados, gerado_em FROM painel.cache_painel WHERE chave = %s", (chave,))
        linha = cur.fetchone()
    return (linha[0], linha[1]) if linha else (None, None)
