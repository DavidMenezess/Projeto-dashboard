"""
main.py
Ponto de entrada da API (FastAPI). Roda na Vercel como uma Vercel Function.

Os dados vêm da API do ProJuris, sincronizados no banco Neon (Postgres):
  - Cron diário da Vercel (vercel.json) chama /api/cron/<etapa> às 6h-7h (Brasília)
  - Botão "Atualizar agora" no painel chama /api/sincronizar/<etapa>, uma etapa por vez
  - Depois de sincronizar, /api/sincronizar/calcular recalcula todos os números do
    painel e guarda prontos em painel.cache_painel — as telas só leem esse cache.

Rotas:
  POST /auth/login, GET /me, GET/POST/PATCH /usuarios   -> login e usuários (tabela painel.usuarios)
  GET  /api/tarefas, /api/processos-parados, /api/processos, /api/clientes,
       /api/sentencas, /api/processos-encerrados, /api/tarefas-remarcadas -> dados do painel (cache)
  GET  /api/tarefas/periodo, /api/clientes/tarefas-periodo -> recortes por período (calculados na hora)
  GET  /api/sincronizacao                        -> quando cada etapa rodou pela última vez
  POST /api/sincronizar/{etapa}                  -> botão "Atualizar agora" (processos, tarefas, andamentos, calcular)
  GET  /api/cron/{etapa}                         -> chamado pelo cron da Vercel (protegido por CRON_SECRET)
  POST /api/atualizar-planilha                   -> só a lista revisada de Decisões favoráveis (o resto é automático)
  GET  /health

Rodar localmente (na pasta do projeto):   uvicorn app.main:app --reload
"""
import logging
import os
import shutil
import tempfile
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

from fastapi import FastAPI, Depends, HTTPException, Request, status, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import settings
from app.database import criar_tabelas, obter_sessao, Usuario
from app.auth import (
    verificar_senha, gerar_hash_senha, criar_token_acesso,
    obter_usuario_autenticado, exigir_administrador, gerar_chave_login,
    exigir_login, limpar_cache_login,
)
from app.rate_limit import verificar_bloqueio, registrar_falha, registrar_sucesso
from app import data_processor as dp
from app import fonte_neon as fn
from app import painel_calculo
from app import cache_memoria
from app.projuris import banco, sync
from app.projuris.cliente import ClienteProjuris

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("dashboard-api")

app = FastAPI(
    title="API — Dashboard Directus Advocacia e Consultoria",
    description="Dados de produção, processos e clientes do escritório, sincronizados da API do ProJuris.",
    version="2.0.0",
    docs_url="/docs" if settings.HABILITAR_DOCS else None,
    redoc_url="/redoc" if settings.HABILITAR_DOCS else None,
    openapi_url="/openapi.json" if settings.HABILITAR_DOCS else None,
)

# Os dados do painel somam ~8 MB de JSON; comprimidos ficam ~10x menores (abre bem mais rápido no celular).
app.add_middleware(GZipMiddleware, minimum_size=1000)

if settings.lista_origens_permitidas:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.lista_origens_permitidas,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH"],
        allow_headers=["*"],
    )


def _data_referencia_configurada() -> datetime | None:
    if not settings.DATA_REFERENCIA_TESTE:
        return None
    return datetime.strptime(settings.DATA_REFERENCIA_TESTE, "%d/%m/%Y")


@app.on_event("startup")
def ao_iniciar():
    """Só garante que as tabelas de usuário existem (no Neon elas já foram criadas)."""
    try:
        criar_tabelas()
    except Exception:  # noqa: BLE001
        logger.exception("Não foi possível conferir as tabelas de usuários.")


def _conectar():
    return banco.conectar(settings.NEON_DATABASE_URL)


def _cliente_projuris() -> ClienteProjuris:
    return ClienteProjuris(settings.PROJURIS_CLIENT_ID, settings.PROJURIS_CLIENT_SECRET)


@app.get("/health", tags=["Infraestrutura"])
def checagem_de_saude():
    return {"status": "ok"}


class LoginRequest(BaseModel):
    """Login por Nome + Sobrenome — mais fácil de lembrar do que e-mail."""
    primeiro_nome: str
    sobrenome: str
    senha: str


@app.post("/auth/login", tags=["Autenticação"])
def login(dados: LoginRequest, sessao: Session = Depends(obter_sessao)):
    """
    Recebe Nome, Sobrenome e senha, confere no banco e devolve um token JWT.
    O dashboard deve enviar esse token no header 'Authorization: Bearer <token>'
    em todas as chamadas seguintes às rotas protegidas.

    Proteção contra força bruta: depois de MAX_TENTATIVAS senhas erradas
    seguidas para a mesma chave de login (nome.sobrenome), essa conta fica
    bloqueada por alguns minutos, mesmo que a senha certa seja digitada
    nesse meio tempo — ver app/rate_limit.py.
    """
    chave_login = gerar_chave_login(dados.primeiro_nome, dados.sobrenome)

    segundos_restantes = verificar_bloqueio(chave_login)
    if segundos_restantes is not None:
        minutos_restantes = max(1, -(-segundos_restantes // 60))  # arredonda pra cima
        logger.warning(
            "Tentativa de login bloqueada por excesso de tentativas: '%s' (faltam %d min).",
            chave_login, minutos_restantes,
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Muitas tentativas erradas seguidas. Tente novamente em {minutos_restantes} minuto(s).",
        )

    usuario = sessao.query(Usuario).filter(Usuario.chave_login == chave_login).first()

    credenciais_invalidas = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Nome, sobrenome ou senha incorretos.",
    )

    if usuario is None or not verificar_senha(dados.senha, usuario.senha_hash):
        # Mensagem genérica de propósito: não revela se o usuário existe ou não,
        # o que dificulta um ataque de enumeração de contas.
        registrar_falha(chave_login)
        logger.info("Tentativa de login malsucedida para '%s'.", chave_login)
        raise credenciais_invalidas

    if usuario.ativo != 1:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Usuário desativado.")

    registrar_sucesso(chave_login)
    usuario.ultimo_login = datetime.now(timezone.utc)
    sessao.commit()

    token = criar_token_acesso(usuario.chave_login)
    logger.info("Login bem-sucedido: %s.", usuario.chave_login)
    return {"access_token": token, "token_type": "bearer"}


@app.get("/me", tags=["Autenticação"])
def obter_meu_usuario(usuario: Usuario = Depends(obter_usuario_autenticado)):
    """
    Dados do usuário logado — o dashboard usa isso para saber o nome, cargo
    e se é administrador. Inclui 'id' pra a tela de Usuários saber quando uma
    linha da tabela é a própria conta de quem está logado (usada pra impedir
    que um admin tire o próprio acesso de admin ou bloqueie a si mesmo sem
    querer — ver PATCH /usuarios/{usuario_id}).
    """
    return {
        "id": usuario.id,
        "primeiro_nome": usuario.primeiro_nome,
        "sobrenome": usuario.sobrenome,
        "nome": f"{usuario.primeiro_nome} {usuario.sobrenome}",
        "cargo": usuario.cargo,
        "tipo": usuario.tipo,
    }


class NovoUsuario(BaseModel):
    """Dados exigidos para um administrador cadastrar um novo usuário."""
    primeiro_nome: str
    sobrenome: str
    senha: str
    cargo: str | None = None
    tipo: str = "normal"  # "admin" ou "normal"


@app.get("/usuarios", tags=["Usuários"])
def listar_usuarios(
    admin: Usuario = Depends(exigir_administrador),
    sessao: Session = Depends(obter_sessao),
):
    """
    Lista todos os usuários cadastrados, com cargo, tipo de acesso e último
    login. Só administradores podem ver esta lista.

    O campo 'sessao_ativa' é uma aproximação: considera que a pessoa ainda
    está "conectada" se o último login foi dentro da janela de validade do
    token (ACCESS_TOKEN_EXPIRE_MINUTES). Não é uma contagem em tempo real
    (isso exigiria um mecanismo à parte, tipo WebSocket) — é uma estimativa
    razoável de quem esteve ativo recentemente.
    """
    limite_sessao_ativa = datetime.now(timezone.utc) - timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    usuarios = sessao.query(Usuario).order_by(Usuario.primeiro_nome).all()

    resultado = []
    for u in usuarios:
        ultimo_login_utc = u.ultimo_login.replace(tzinfo=timezone.utc) if u.ultimo_login else None
        resultado.append({
            "id": u.id,
            "primeiro_nome": u.primeiro_nome,
            "sobrenome": u.sobrenome,
            "nome": f"{u.primeiro_nome} {u.sobrenome}",
            "chave_login": u.chave_login,
            "cargo": u.cargo,
            "tipo": u.tipo,
            "ativo": bool(u.ativo),
            "criado_em": u.criado_em.strftime("%d/%m/%Y") if u.criado_em else None,
            "ultimo_login": ultimo_login_utc.strftime("%d/%m/%Y %H:%M") if ultimo_login_utc else None,
            "sessao_ativa": bool(ultimo_login_utc and ultimo_login_utc > limite_sessao_ativa),
        })
    return {"usuarios": resultado}


@app.post("/usuarios", status_code=status.HTTP_201_CREATED, tags=["Usuários"])
def criar_usuario(
    dados: NovoUsuario,
    admin: Usuario = Depends(exigir_administrador),
    sessao: Session = Depends(obter_sessao),
):
    """Cria um novo usuário. Só administradores podem cadastrar outras pessoas."""
    if dados.tipo not in ("admin", "normal"):
        raise HTTPException(status_code=422, detail="Campo 'tipo' deve ser 'admin' ou 'normal'.")

    if len(dados.senha) < 8:
        raise HTTPException(status_code=422, detail="A senha deve ter pelo menos 8 caracteres.")

    chave_login = gerar_chave_login(dados.primeiro_nome, dados.sobrenome)
    ja_existe = sessao.query(Usuario).filter(Usuario.chave_login == chave_login).first()
    if ja_existe:
        raise HTTPException(
            status_code=409,
            detail="Já existe um usuário com este nome e sobrenome. Use um sobrenome mais completo para diferenciar.",
        )

    novo = Usuario(
        primeiro_nome=dados.primeiro_nome,
        sobrenome=dados.sobrenome,
        chave_login=chave_login,
        senha_hash=gerar_hash_senha(dados.senha),
        cargo=dados.cargo,
        tipo=dados.tipo,
        ativo=1,
    )
    sessao.add(novo)
    sessao.commit()
    limpar_cache_login()

    logger.info("Usuário '%s' criado por '%s'.", novo.chave_login, admin.chave_login)
    return {
        "id": novo.id, "primeiro_nome": novo.primeiro_nome, "sobrenome": novo.sobrenome,
        "chave_login": novo.chave_login, "cargo": novo.cargo, "tipo": novo.tipo,
    }


class AtualizarUsuario(BaseModel):
    """
    Dados para editar um usuário já cadastrado — todos os campos são
    opcionais: manda só o que quer mudar, o resto fica como está.
    """
    primeiro_nome: str | None = None
    sobrenome: str | None = None
    senha: str | None = None  # deixe de fora (ou null) para manter a senha atual
    cargo: str | None = None
    tipo: str | None = None  # "admin" ou "normal"
    ativo: bool | None = None


@app.patch("/usuarios/{usuario_id}", tags=["Usuários"])
def editar_usuario(
    usuario_id: int,
    dados: AtualizarUsuario,
    admin: Usuario = Depends(exigir_administrador),
    sessao: Session = Depends(obter_sessao),
):
    """
    Edita um usuário já cadastrado: nome/sobrenome (o que também muda o
    login, já que ele é gerado a partir disso), cargo, tipo de acesso
    (admin/normal), status (ativo/bloqueado) e/ou senha. Só administradores
    podem editar.

    Por segurança, um administrador não pode mudar o próprio tipo de acesso
    nem o próprio status por aqui — isso evita que alguém se tire de
    administrador ou bloqueie a própria conta sem querer e fique sem
    conseguir desfazer. Se for realmente necessário, outro administrador
    precisa fazer essa alteração específica.
    """
    usuario = sessao.query(Usuario).filter(Usuario.id == usuario_id).first()
    if usuario is None:
        raise HTTPException(status_code=404, detail="Usuário não encontrado.")

    eh_a_propria_conta = usuario.id == admin.id

    if dados.tipo is not None:
        if dados.tipo not in ("admin", "normal"):
            raise HTTPException(status_code=422, detail="Campo 'tipo' deve ser 'admin' ou 'normal'.")
        if eh_a_propria_conta and dados.tipo != usuario.tipo:
            raise HTTPException(
                status_code=422,
                detail="Você não pode alterar seu próprio tipo de acesso. Peça para outro administrador fazer essa alteração.",
            )
        usuario.tipo = dados.tipo

    if dados.ativo is not None:
        if eh_a_propria_conta and dados.ativo != bool(usuario.ativo):
            raise HTTPException(
                status_code=422,
                detail="Você não pode ativar/bloquear a própria conta. Peça para outro administrador fazer essa alteração.",
            )
        usuario.ativo = 1 if dados.ativo else 0

    if dados.primeiro_nome is not None or dados.sobrenome is not None:
        novo_primeiro = dados.primeiro_nome if dados.primeiro_nome is not None else usuario.primeiro_nome
        novo_sobrenome = dados.sobrenome if dados.sobrenome is not None else usuario.sobrenome
        nova_chave = gerar_chave_login(novo_primeiro, novo_sobrenome)
        if nova_chave != usuario.chave_login:
            colisao = sessao.query(Usuario).filter(
                Usuario.chave_login == nova_chave, Usuario.id != usuario.id
            ).first()
            if colisao:
                raise HTTPException(
                    status_code=409,
                    detail="Já existe outro usuário com esse nome e sobrenome. Use um sobrenome mais completo para diferenciar.",
                )
        usuario.primeiro_nome = novo_primeiro
        usuario.sobrenome = novo_sobrenome
        usuario.chave_login = nova_chave

    if dados.cargo is not None:
        usuario.cargo = dados.cargo

    if dados.senha is not None and dados.senha != "":
        if len(dados.senha) < 8:
            raise HTTPException(status_code=422, detail="A senha deve ter pelo menos 8 caracteres.")
        usuario.senha_hash = gerar_hash_senha(dados.senha)

    sessao.commit()
    limpar_cache_login()
    logger.info("Usuário '%s' editado por '%s'.", usuario.chave_login, admin.chave_login)

    return {
        "id": usuario.id,
        "primeiro_nome": usuario.primeiro_nome,
        "sobrenome": usuario.sobrenome,
        "chave_login": usuario.chave_login,
        "cargo": usuario.cargo,
        "tipo": usuario.tipo,
        "ativo": bool(usuario.ativo),
    }


# ---------------------------------------------------------------------------
# Dados do painel — lidos prontos do cache (painel.cache_painel)
# ---------------------------------------------------------------------------

def _servir_cache(chave: str, request: Request):
    """Entrega o JSON pronto da memória (já comprimido); 304 se o navegador já tem esta versão."""
    item = cache_memoria.obter(chave)
    if item is None:
        raise HTTPException(status_code=503, detail="Dados ainda não calculados. Clique em \"Atualizar agora\" ou aguarde a sincronização diária.")
    cabecalhos = {"ETag": item["etag"], "Cache-Control": "private, no-cache", "Vary": "Accept-Encoding"}
    if request.headers.get("if-none-match") == item["etag"]:
        return Response(status_code=304, headers=cabecalhos)
    if "gzip" in request.headers.get("accept-encoding", ""):
        return Response(item["gzip"], media_type="application/json", headers={**cabecalhos, "Content-Encoding": "gzip"})
    return Response(cache_memoria.bruto(item), media_type="application/json", headers=cabecalhos)


@app.get("/api/despertar", tags=["Dados"], include_in_schema=False)
def despertar():
    """Chamado quando a tela de login aparece: acorda o Neon (que dorme após 5 min parado)
    e deixa os dados na memória enquanto a pessoa digita a senha. Não devolve dado nenhum."""
    try:
        cache_memoria.atualizar()
    except Exception:  # noqa: BLE001
        logger.warning("Não foi possível pré-carregar o painel.", exc_info=True)
    return {"ok": True}


@app.get("/api/tarefas", tags=["Dados"])
def obter_dados_tarefas(request: Request, usuario: str = Depends(exigir_login)):
    """Produção por ano, tipos de tarefa, pendências e detalhamento. Requer login."""
    return _servir_cache("tarefas", request)


@app.get("/api/processos-parados", tags=["Dados"])
def obter_dados_processos_parados(request: Request, usuario: str = Depends(exigir_login)):
    return _servir_cache("processos_parados", request)


@app.get("/api/processos", tags=["Dados"])
def obter_dados_processos(request: Request, usuario: str = Depends(exigir_login)):
    return _servir_cache("processos", request)


@app.get("/api/sentencas", tags=["Dados"])
def obter_dados_sentencas(request: Request, usuario: str = Depends(exigir_login)):
    return _servir_cache("sentencas", request)


@app.get("/api/processos-encerrados", tags=["Dados"])
def obter_processos_encerrados(request: Request, usuario: str = Depends(exigir_login)):
    return _servir_cache("encerrados", request)


@app.get("/api/tarefas-remarcadas", tags=["Dados"])
def obter_tarefas_remarcadas(request: Request, usuario: str = Depends(exigir_login)):
    return _servir_cache("remarcacoes", request)


@app.get("/api/clientes", tags=["Dados"])
def obter_dados_clientes(request: Request, usuario: str = Depends(exigir_login)):
    return _servir_cache("clientes", request)


def _validar_periodo(inicio: str, fim: str) -> tuple[datetime, datetime]:
    try:
        data_inicio = datetime.strptime(inicio, "%Y-%m-%d")
        data_fim = datetime.strptime(fim, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=422, detail="As datas devem estar no formato AAAA-MM-DD.")
    if data_fim < data_inicio:
        raise HTTPException(status_code=422, detail="A data final não pode ser anterior à data inicial.")
    return data_inicio, data_fim


_tarefas_carregadas_de = None  # gerado_em do cálculo cujas tarefas já estão na memória


def _preparar_tarefas_do_neon():
    """Os recortes por período leem as tarefas do Neon; só relê quando houve cálculo novo."""
    global _tarefas_carregadas_de
    item = cache_memoria.obter("tarefas")
    versao = item["gerado_em"] if item else None
    if versao is not None and versao == _tarefas_carregadas_de:
        return
    with _conectar() as con:
        fn.carregar_tarefas_do_neon(con)
    _tarefas_carregadas_de = versao


@app.get("/api/tarefas/periodo", tags=["Dados"])
def obter_dados_tarefas_periodo(inicio: str, fim: str, usuario: str = Depends(exigir_login)):
    """Produção / tipos de tarefa / indicadores num período livre (modo Apresentação). Requer login."""
    data_inicio, data_fim = _validar_periodo(inicio, fim)
    _preparar_tarefas_do_neon()
    return dp.processar_tarefas_periodo(fn.FONTE_TAREFAS, data_inicio, data_fim)


@app.get("/api/clientes/tarefas-periodo", tags=["Dados"])
def obter_tarefas_por_cliente_periodo(inicio: str, fim: str, usuario: str = Depends(exigir_login)):
    """Tarefas concluídas por cliente num período livre. Requer login."""
    data_inicio, data_fim = _validar_periodo(inicio, fim)
    _preparar_tarefas_do_neon()
    return dp.processar_tarefas_por_cliente_periodo(fn.FONTE_TAREFAS, data_inicio, data_fim)


# ---------------------------------------------------------------------------
# Sincronização com o ProJuris
# ---------------------------------------------------------------------------
ETAPAS = ("processos", "andamentos", "tarefas", "calcular")


def _executar_etapa(etapa: str) -> dict:
    url = settings.NEON_DATABASE_URL
    if etapa == "calcular":
        inicio = datetime.now(timezone.utc)
        with _conectar() as con:
            resultado = painel_calculo.recalcular(con, data_referencia=_data_referencia_configurada())
            banco.registrar_etapa(con, "calcular", not resultado["erros"], len(resultado["calculados"]),
                                  "; ".join(f"{k}: {v}" for k, v in resultado["erros"].items()) or None, inicio)
        cache_memoria.invalidar()
        return {"etapa": "calcular", "ok": not resultado["erros"], **resultado}
    cliente = _cliente_projuris()
    if etapa == "processos":
        return sync.sincronizar_processos(cliente, url)
    if etapa == "andamentos":
        return sync.sincronizar_andamentos(cliente, url, dias=7)
    if etapa == "tarefas":
        return sync.sincronizar_tarefas(cliente, url)
    raise HTTPException(status_code=404, detail=f"Etapa desconhecida: {etapa}. Use: {', '.join(ETAPAS)}.")


@app.get("/api/sincronizacao", tags=["Sincronização"])
def status_sincronizacao(usuario: str = Depends(exigir_login)):
    """Quando cada etapa rodou pela última vez — mostrado no painel ("Atualizado em ...")."""
    with _conectar() as con, con.cursor() as cur:
        cur.execute("SELECT etapa, iniciado_em, concluido_em, sucesso, registros, mensagem FROM painel.sincronizacao "
                    "WHERE etapa IN ('processos', 'andamentos', 'tarefas', 'calcular') ORDER BY etapa")
        etapas = [dict(zip(["etapa", "iniciado_em", "concluido_em", "sucesso", "registros", "mensagem"], r))
                  for r in cur.fetchall()]
        cur.execute("SELECT max(gerado_em) FROM painel.cache_painel")
        gerado = cur.fetchone()[0]
    return {"etapas": etapas, "dados_calculados_em": gerado, "ordem": list(ETAPAS)}


@app.post("/api/sincronizar/{etapa}", tags=["Sincronização"])
def sincronizar_agora(etapa: str, usuario: Usuario = Depends(obter_usuario_autenticado)):
    """Botão "Atualizar agora": o painel chama as etapas em sequência
    (processos -> andamentos -> tarefas -> calcular), cada uma dentro do limite de tempo da Vercel."""
    if etapa not in ETAPAS:
        raise HTTPException(status_code=404, detail=f"Etapa desconhecida: {etapa}.")
    logger.info("Sincronização manual '%s' pedida por '%s'.", etapa, usuario.chave_login)
    resultado = _executar_etapa(etapa)
    if not resultado.get("ok"):
        raise HTTPException(status_code=502, detail=f"Falha na etapa '{etapa}': {resultado.get('mensagem') or resultado.get('erros')}")
    return resultado


@app.get("/api/cron/{etapa}", tags=["Sincronização"], include_in_schema=False)
def sincronizar_cron(etapa: str, request: Request):
    """Chamado pelo cron da Vercel. A Vercel envia 'Authorization: Bearer <CRON_SECRET>'."""
    segredo = settings.CRON_SECRET
    if not segredo or request.headers.get("Authorization") != f"Bearer {segredo}":
        return JSONResponse({"erro": "Não autorizado"}, status_code=401)
    if etapa == "diario":
        # Etapas rápidas juntas (processos + andamentos levam ~30 s); tarefas e cálculo têm crons próprios.
        return {"resultados": [_executar_etapa("processos"), _executar_etapa("andamentos")]}
    if etapa not in ETAPAS:
        return JSONResponse({"erro": "Etapa desconhecida"}, status_code=404)
    return _executar_etapa(etapa)


# ---------------------------------------------------------------------------
# Lista revisada de Decisões favoráveis (única planilha que continua manual)
# ---------------------------------------------------------------------------
@app.post("/api/atualizar-planilha", tags=["Dados"])
async def atualizar_planilha(
    tipo: str = Form(...),
    arquivo: UploadFile = File(...),
    usuario: Usuario = Depends(obter_usuario_autenticado),
):
    """
    Desde a integração com a API do ProJuris, Processos, Andamentos e Tarefas
    são atualizados sozinhos. Só a lista REVISADA de decisões favoráveis
    (tipo "decisoes") continua sendo enviada em planilha: ela substitui o
    conteúdo da tabela painel.decisoes_favoraveis e recalcula a aba Sentenças.
    """
    if tipo != "decisoes":
        raise HTTPException(
            status_code=410,
            detail="Esta planilha não é mais necessária: os dados vêm direto da API do ProJuris. Use o botão \"Atualizar agora\".",
        )
    sufixo = Path(arquivo.filename or "").suffix or ".xlsx"
    with tempfile.NamedTemporaryFile(suffix=sufixo, delete=False) as tmp:
        shutil.copyfileobj(arquivo.file, tmp)
        caminho = tmp.name
    await arquivo.close()
    try:
        validacao = dp.validar_planilha_atualizacao("decisoes", caminho)
        if not validacao["valido"]:
            raise HTTPException(status_code=422, detail=validacao["motivo"])
        linhas = fn.ler_planilha_decisoes(caminho)
    finally:
        os.unlink(caminho)
    with _conectar() as con:
        total = fn.substituir_decisoes(con, linhas, usuario.chave_login)
        painel_calculo.recalcular(con, data_referencia=_data_referencia_configurada())
    cache_memoria.invalidar()
    logger.info("Lista de decisões favoráveis substituída por '%s' (%d linhas).", usuario.chave_login, total)
    return {"sucesso": True, "tipo": tipo, "nome_exibicao": "Decisões favoráveis (lista revisada)", "total_linhas": total,
            "colunas_extras_ignoradas": validacao.get("colunas_extras", [])}
