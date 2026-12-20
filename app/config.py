"""
config.py

Ponto único de leitura das variáveis de ambiente (arquivo .env).

Por que isso existe separado:
Assim nenhuma outra parte do código lê o .env diretamente — todo mundo importa
o objeto `settings` daqui. Se um dia mudar de onde vem a configuração (ex: de
.env para um serviço de segredos na nuvem), só este arquivo muda.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # --- Segurança / login ---
    SECRET_KEY: str
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60

    # --- Banco de dados de usuários ---
    DATABASE_URL: str = "sqlite:///./data/usuarios.db"

    # --- Arquivos de dados (planilhas) ---
    CAMINHO_PLANILHA_TAREFAS: str = "./data/tarefas.xlsx"
    CAMINHO_PLANILHA_PROCESSOS_PARADOS: str = "./data/processos_parados.xlsx"
    CAMINHO_PLANILHA_PROCESSOS: str = "./data/processos.xlsx"
    CAMINHO_PLANILHA_ANDAMENTOS: str = "./data/andamentos.xlsx"
    # Lista revisada de decisões favoráveis (lida no texto completo das publicações) — ver processar_decisoes
    CAMINHO_PLANILHA_DECISOES: str = "./data/decisoes_favoraveis.xlsx"

    # --- CORS ---
    # Na Vercel o painel e a API ficam no MESMO endereço, então não precisa de CORS (deixe vazio).
    ORIGENS_PERMITIDAS: str = ""

    # --- Documentação interativa da API (/docs, /redoc, /openapi.json) ---
    # Fica ligada por padrão porque é útil durante o desenvolvimento (testar
    # rota sem precisar escrever código). Em produção, qualquer pessoa sem
    # login conseguiria abrir /docs e ver o mapa completo de todas as rotas
    # da API — não dá pra roubar dado só com isso (ainda precisa de um token
    # válido), mas facilita a vida de quem for tentar atacar. Coloque
    # HABILITAR_DOCS=false no .env de produção pra desligar.
    HABILITAR_DOCS: bool = True

    # --- Apenas para testes locais com planilhas antigas ---
    # Se preenchida (formato DD/MM/AAAA), a API usa essa data como "hoje" ao
    # calcular prazos e o filtro de "90 a 120 dias parado", em vez da data
    # real do sistema. Deixe em branco em produção — sem isso, a API sempre
    # usa a data real, que é o comportamento correto quando a planilha está
    # sendo atualizada de verdade.
    DATA_REFERENCIA_TESTE: str = ""

    # --- Integração ProJuris + Neon (migração para a Vercel) ---
    # Banco Postgres no Neon (dados do painel + usuários). No PC: .env; na Vercel: variáveis de ambiente.
    NEON_DATABASE_URL: str = ""
    PROJURIS_CLIENT_ID: str = ""
    PROJURIS_CLIENT_SECRET: str = ""
    # Segredo que a Vercel envia ao chamar o cron (Authorization: Bearer <CRON_SECRET>).
    CRON_SECRET: str = ""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @property
    def url_banco_usuarios(self) -> str:
        """Com o Neon configurado, os usuários ficam lá (tabela painel.usuarios);
        senão, continua o SQLite local de antes (útil só para testes)."""
        if self.NEON_DATABASE_URL:
            url = self.NEON_DATABASE_URL
            for prefixo in ("postgresql://", "postgres://"):
                if url.startswith(prefixo):
                    return "postgresql+psycopg://" + url[len(prefixo):]
            return url
        return self.DATABASE_URL

    @property
    def lista_origens_permitidas(self) -> list[str]:
        """Transforma 'a,b,c' do .env em ['a', 'b', 'c'] para o FastAPI."""
        return [origem.strip() for origem in self.ORIGENS_PERMITIDAS.split(",") if origem.strip()]


# Instância única, importada por todo o resto do projeto.
settings = Settings()
