"""
Converte os registros da API do ProJuris em linhas das tabelas do schema "painel" no Neon.

Datas: a API manda milissegundos desde 1970 (UTC). As datas "de calendário"
(previsão, distribuição, andamento...) chegam como meia-noite de Brasília
(03:00 UTC), por isso a conversão usa o fuso de Brasília (UTC-3, sem horário de verão).
"""
import json
from datetime import date, datetime, timedelta, timezone

FUSO_BRASILIA = timezone(timedelta(hours=-3))


def _data(ms) -> date | None:
    if ms in (None, "", 0):
        return None
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=FUSO_BRASILIA).date()
    except (TypeError, ValueError, OSError):
        return None


def _instante(ms) -> datetime | None:
    if ms in (None, "", 0):
        return None
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return None


def _valor(campo):
    """Campos do tipo {"chave": 1, "valor": "Ativo"} viram só o texto."""
    if isinstance(campo, dict):
        return campo.get("valor") or campo.get("nome")
    return campo


def _juntar(nomes, sep=" | "):
    nomes = [n for n in nomes if n]
    return sep.join(dict.fromkeys(nomes)) or None


def _sem_sufixo(numero):
    """'0839308-49.2026.8.10.0000 (CNJ)' -> '0839308-49.2026.8.10.0000'."""
    if not numero:
        return None
    return numero.rsplit(" (", 1)[0].strip()


def _jsonb(obj):
    return json.dumps(obj, ensure_ascii=False, default=str) if obj is not None else None


# ---------------------------------------------------------------- processos
def linha_processo(resumo: dict | None, completo: dict | None) -> dict:
    r, c = resumo or {}, completo or {}
    numeros = c.get("processoNumeroWs") or []
    cnj = next((n.get("numeroDoProcesso") for n in numeros if n.get("tipoNumeracao") == "PADRAO_CNJ" and n.get("principal")), None) \
        or next((n.get("numeroDoProcesso") for n in numeros if n.get("tipoNumeracao") == "PADRAO_CNJ"), None)
    numero_resumo = r.get("numeroProcesso") or ""
    if not cnj and numero_resumo.endswith("(CNJ)"):
        cnj = _sem_sufixo(numero_resumo)

    envolvidos = c.get("processoEnvolvidoSimplificadoWs") or []
    ativas = [e.get("nomePessoaEnvolvido") for e in envolvidos if e.get("participacao") == "PARTE_ATIVA"]
    passivas = [e.get("nomePessoaEnvolvido") for e in envolvidos if e.get("participacao") == "PARTE_PASSIVA"]

    responsaveis = [x.get("nomeCompleto") for x in (r.get("responsaveis") or [])] \
        or [x.get("valor") for x in (c.get("responsaveis") or [])]

    dados = dict(c) if c else None
    if dados:
        dados.pop("andamentoWs", None)

    return {
        "codigo_processo": r.get("codigoProcesso") or c.get("codigoProcesso"),
        "identificador": r.get("identificador") or c.get("identificador"),
        "numero_cnj": cnj,
        "numero_processo": _sem_sufixo(numero_resumo) or cnj,
        "assunto": c.get("assunto") or r.get("assunto"),
        "situacao": _valor(c.get("situacaoProcesso")),
        "area": _valor(c.get("area")),
        "fase": _valor(c.get("fase")),
        "justica": _valor(c.get("tipoJustica")),
        "instancia": r.get("instancia") or c.get("tipoInstancia"),
        "orgao": _valor(r.get("orgao")) or _valor(c.get("vara")),
        "orgao_julgador": _valor(r.get("orgaoJulgador")),
        "tipo_processo": c.get("tipoProcesso") or r.get("flProcessoTipo"),
        "estado": _valor(c.get("estado")),
        "cidade": _valor(c.get("cidade")),
        "cliente": r.get("nomeCliente"),
        "envolvimento_cliente": r.get("envolvimentoCliente"),
        "parte_contraria": r.get("nomeEnvolvido"),
        "partes_ativas": _juntar(ativas),
        "partes_passivas": _juntar(passivas),
        "responsaveis": _juntar(responsaveis, ", "),
        "valor_acao": c.get("valorAcao"),
        "data_cadastro": _data(c.get("dataCadastroProcesso")),
        "data_distribuicao": _data(c.get("dataDistribuicao")),
        "data_arquivamento": _data(c.get("dataArquivamento")),
        "data_encerramento": _data(c.get("dataEncerramento")),
        "fl_encerrado": r.get("flEncerrado") if r else None,
        "fl_parado": r.get("flParado") if r else None,
        "data_ultima_modificacao": _instante(c.get("dataUltimaModificacao") or r.get("dataUltimaModificacao")),
        "resumo": _jsonb(r) if r else None,
        "dados": _jsonb(dados),
        "tem_detalhe": bool(c),
    }


# ---------------------------------------------------------------- tarefas
CAMPOS_VINCULO = ("modulo", "chaveModulo", "identificadorModulo", "numeroProcesso", "parteAtiva",
                  "partePassiva", "clientes", "clienteAtendimento", "contrarioAtendimento", "codigoProcessoVinculo")


def agrupar_tarefas(registros) -> dict:
    """A API repete a mesma tarefa uma vez por vínculo (processo, atendimento, intimação...).
    Junta as repetições pelo identificador (TAR.xxxx), guardando a lista de vínculos."""
    grupos: dict[str, dict] = {}
    for t in registros:
        ident = t.get("identificador")
        if not ident:
            continue
        vinculo = {k: t.get(k) for k in CAMPOS_VINCULO}
        vinculo["modulo"] = _valor(vinculo["modulo"])
        if ident not in grupos:
            base = {k: v for k, v in t.items() if k not in CAMPOS_VINCULO}
            grupos[ident] = {"base": base, "vinculos": [vinculo]}
        else:
            grupos[ident]["vinculos"].append(vinculo)
    return grupos


def linha_tarefa(ident: str, grupo: dict) -> dict:
    b, vinculos = grupo["base"], grupo["vinculos"]
    numero_processo = next((v["numeroProcesso"] for v in vinculos if v.get("numeroProcesso")), None)
    clientes = []
    for v in vinculos:
        clientes.append(v.get("clienteAtendimento"))
        for cli in v.get("clientes") or []:
            clientes.append(cli.get("nome") if isinstance(cli, dict) else cli)
    return {
        "identificador": ident,
        "codigo_tarefa": b.get("codigoTarefa"),
        "codigo_tarefa_evento": b.get("codigoTarefaEvento"),
        "tipo": b.get("nomeTarefaTipo"),
        "titulo": b.get("titulo"),
        "descricao": b.get("descricao"),
        "situacao": b.get("situacao"),
        "concluida": b.get("flagSituacaoConcluida"),
        "data_criacao": _instante(b.get("dataInclusao")),
        "data_prevista": _data(b.get("dataConclusaoPrevista")),
        "data_fatal": _data(b.get("dataLimite")),
        "data_conclusao": _data(b.get("dataConclusao")),
        "responsaveis": b.get("usuarioResponsaveis"),
        "concluida_por": b.get("concluidaPor"),
        "numero_processo": numero_processo,
        "cliente": _juntar(clientes),
        "vinculos": _jsonb(vinculos),
        "dados": _jsonb(b),
    }


# ---------------------------------------------------------------- andamentos
def linha_andamento(a: dict) -> dict:
    return {
        "codigo_andamento": a.get("codigoAndamento"),
        "identificador": a.get("identificador"),
        "codigo_processo": a.get("codigoRegistroVinculo"),
        "data_andamento": _data(a.get("dataAndamento")),
        "tipo": a.get("nomeTipoAndamento"),
        "descricao": a.get("descricaoAndamento"),
        "responsaveis": _juntar([x.get("valor") for x in (a.get("responsaveis") or [])], ", "),
        "dados": _jsonb({k: v for k, v in a.items() if k != "descricaoAndamento"}),
    }
