"""
Etapas de sincronização ProJuris -> Neon.

Cada etapa é independente e cabe numa função da Vercel (limite de 300 s no plano grátis):
  - processos   : listagem resumida (~15 s) + dados completos SÓ dos processos novos
  - tarefas     : todas as tarefas (~140 s), detectando remarcações
  - andamentos  : andamentos dos últimos N dias (poucos segundos)
  - detalhes    : renova os dados completos dos processos (lenta no ProJuris; na Vercel, em partes)

Importante: cada etapa PRIMEIRO baixa tudo do ProJuris e SÓ DEPOIS abre a conexão com o
Neon para gravar. O ProJuris pode demorar minutos, e o Neon grátis encerra conexões paradas
(o banco "adormece" após 5 min sem uso) — por isso nunca seguramos conexão aberta esperando a API.

A carga inicial (scripts/carga_inicial.py) usa as mesmas funções, sem limite de tempo.
"""
from datetime import date, datetime, timedelta, timezone

from app.projuris import banco, mapeamento
from app.projuris.cliente import ClienteProjuris


def _registrar(url, etapa, sucesso, registros, mensagem, inicio):
    try:
        with banco.conectar(url) as con:
            banco.registrar_etapa(con, etapa, sucesso, registros, mensagem, inicio)
    except Exception:
        pass  # o registro é só informativo; não derruba a sincronização


def _executar(url, etapa, baixar, gravar):
    """baixar() -> dados ; gravar(con, dados) -> (registros, mensagem)"""
    inicio = datetime.now(timezone.utc)
    try:
        dados = baixar()
        with banco.conectar(url) as con:
            registros, mensagem = gravar(con, dados)
            con.commit()
        _registrar(url, etapa, True, registros, mensagem, inicio)
        return {"etapa": etapa, "ok": True, "registros": registros, "mensagem": mensagem}
    except Exception as erro:  # nada é gravado pela metade: a transação é desfeita
        mensagem = f"{type(erro).__name__}: {erro}"
        _registrar(url, etapa, False, None, mensagem, inicio)
        return {"etapa": etapa, "ok": False, "mensagem": mensagem}


def sincronizar_processos(cliente: ClienteProjuris, url, progresso=None, max_detalhes_individuais=60):
    def baixar():
        resumos = list(cliente.processos_resumo(progresso))
        with banco.conectar(url) as con, con.cursor() as cur:
            cur.execute("SELECT codigo_processo FROM painel.processos WHERE dados IS NOT NULL")
            ja_detalhados = {r[0] for r in cur.fetchall()}
        sem_detalhe = {r.get("codigoProcesso") for r in resumos} - ja_detalhados
        # Processos novos (poucos por dia): busca os dados completos de cada um, um por um.
        # Se forem muitos (ex.: primeira execução), ficam para a etapa "detalhes".
        detalhes = {}
        if len(sem_detalhe) <= max_detalhes_individuais:
            for codigo in sem_detalhe:
                try:
                    detalhes[codigo] = cliente.processo_detalhe(codigo)
                except Exception:
                    pass
        return resumos, detalhes, sem_detalhe

    def gravar(con, dados):
        resumos, detalhes, sem_detalhe = dados
        linhas = [mapeamento.linha_processo(r, detalhes.get(r.get("codigoProcesso"))) for r in resumos]
        banco.gravar_processos(con, linhas)
        faltando = len(sem_detalhe) - len(detalhes)
        return len(linhas), f"{len(detalhes)} processo(s) novo(s) detalhado(s); {faltando} sem dados completos"

    return _executar(url, "processos", baixar, gravar)


def sincronizar_detalhes(cliente: ClienteProjuris, url, pagina_inicial=0, max_paginas=None, progresso=None):
    def baixar():
        return list(cliente.processos_completos(progresso, pagina_inicial, max_paginas))

    def gravar(con, completos):
        linhas = [mapeamento.linha_processo(None, c) for c in completos]
        # sem o resumo, não sobrescreve cliente/polo/responsáveis: só preenche os campos do detalhe
        with con.cursor() as cur:
            cur.executemany(
                "UPDATE painel.processos SET situacao=%(situacao)s, area=%(area)s, fase=%(fase)s, justica=%(justica)s, "
                "tipo_processo=%(tipo_processo)s, estado=%(estado)s, cidade=%(cidade)s, partes_ativas=%(partes_ativas)s, "
                "partes_passivas=%(partes_passivas)s, valor_acao=%(valor_acao)s, data_cadastro=%(data_cadastro)s, "
                "data_distribuicao=%(data_distribuicao)s, data_arquivamento=%(data_arquivamento)s, "
                "data_encerramento=%(data_encerramento)s, numero_cnj=COALESCE(%(numero_cnj)s, numero_cnj), "
                "data_ultima_modificacao=%(data_ultima_modificacao)s, dados=%(dados)s::jsonb, "
                "detalhe_atualizado_em=now(), atualizado_em=now() WHERE codigo_processo=%(codigo_processo)s", linhas)
        return len(linhas), f"páginas a partir de {pagina_inicial}"

    return _executar(url, "detalhes", baixar, gravar)


def sincronizar_tarefas(cliente: ClienteProjuris, url, progresso=None):
    def baixar():
        grupos = mapeamento.agrupar_tarefas(cliente.tarefas(progresso))
        return [mapeamento.linha_tarefa(k, v) for k, v in grupos.items()]

    def gravar(con, linhas):
        n, remarcadas = banco.gravar_tarefas(con, linhas)
        return n, f"{remarcadas} remarcação(ões) detectada(s)"

    return _executar(url, "tarefas", baixar, gravar)


def sincronizar_andamentos(cliente: ClienteProjuris, url, dias=7, data_inicio: date | None = None,
                           data_fim: date | None = None, progresso=None, etapa="andamentos"):
    fim = data_fim or date.today()
    inicio = data_inicio or (fim - timedelta(days=dias))

    def baixar():
        return [mapeamento.linha_andamento(a) for a in cliente.andamentos(inicio.isoformat(), fim.isoformat(), progresso)]

    def gravar(con, linhas):
        banco.gravar_andamentos(con, linhas)
        return len(linhas), f"{inicio:%d/%m/%Y} a {fim:%d/%m/%Y}"

    return _executar(url, etapa, baixar, gravar)
