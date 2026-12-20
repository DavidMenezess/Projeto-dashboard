"""
Leva para o Neon o que só existia no servidor/PC (roda uma vez):
  1. Usuários do painel (data/usuarios.db) — as senhas continuam as mesmas
     (só o "hash" da senha é copiado; ninguém vê a senha original).
  2. Lista revisada de Decisões favoráveis (data/decisoes_favoraveis.xlsx).
  3. Histórico de tarefas remarcadas (data/remarcacoes_tarefas.json).

Uso (na pasta C:\\projetos):   python scripts\\importar_historico.py
Pode rodar de novo: usuários já existentes são atualizados, decisões são
substituídas e remarcações já importadas não são duplicadas.
"""
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone

PASTA = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PASTA)
sys.path.insert(0, os.path.join(PASTA, "scripts"))
from testar_projuris import ler_env  # noqa: E402
from app.projuris import banco  # noqa: E402
from app.projuris.mapeamento import FUSO_BRASILIA  # noqa: E402


def br(texto):
    return datetime.strptime(texto, "%d/%m/%Y").date() if texto else None


def main():
    env = ler_env(os.path.join(PASTA, ".env"))
    url = env.get("NEON_DATABASE_URL")
    if not url:
        sys.exit("NEON_DATABASE_URL não encontrada no .env.")
    from app import fonte_neon as fn  # importa depois de conferir o .env

    with banco.conectar(url) as con, con.cursor() as cur:
        # 1) Usuários
        caminho_db = os.path.join(PASTA, "data", "usuarios.db")
        if os.path.exists(caminho_db):
            lite = sqlite3.connect(caminho_db)
            lite.row_factory = sqlite3.Row
            usuarios = [dict(r) for r in lite.execute("SELECT * FROM usuarios")]
            lite.close()
            for u in usuarios:
                cur.execute(
                    "INSERT INTO painel.usuarios (primeiro_nome, sobrenome, chave_login, senha_hash, cargo, tipo, ativo, criado_em, ultimo_login) "
                    "VALUES (%(primeiro_nome)s, %(sobrenome)s, %(chave_login)s, %(senha_hash)s, %(cargo)s, %(tipo)s, %(ativo)s, %(criado_em)s, %(ultimo_login)s) "
                    "ON CONFLICT (chave_login) DO UPDATE SET primeiro_nome=EXCLUDED.primeiro_nome, sobrenome=EXCLUDED.sobrenome, "
                    "senha_hash=EXCLUDED.senha_hash, cargo=EXCLUDED.cargo, tipo=EXCLUDED.tipo, ativo=EXCLUDED.ativo", u)
            print(f"1) Usuários: {len(usuarios)} importado(s) — " + ", ".join(u["chave_login"] for u in usuarios))
        else:
            print("1) Usuários: data/usuarios.db não encontrado — pulei.")

        # 2) Decisões favoráveis
        caminho_dec = os.path.join(PASTA, "data", "decisoes_favoraveis.xlsx")
        if os.path.exists(caminho_dec):
            linhas = fn.ler_planilha_decisoes(caminho_dec)
            con.commit()
            total = fn.substituir_decisoes(con, linhas, "importação inicial")
            print(f"2) Decisões favoráveis: {total} linha(s).")
        else:
            print("2) Decisões favoráveis: planilha não encontrada — pulei.")

        # 3) Remarcações
        caminho_rem = os.path.join(PASTA, "data", "remarcacoes_tarefas.json")
        if os.path.exists(caminho_rem):
            eventos = json.load(open(caminho_rem, encoding="utf-8")).get("eventos", [])
            cur.execute("DELETE FROM painel.tarefas_remarcacoes WHERE origem = 'planilhas'")
            for e in eventos:
                detectado = datetime.strptime(e["detectado_em"], "%d/%m/%Y").replace(hour=12, tzinfo=FUSO_BRASILIA)
                cur.execute(
                    "INSERT INTO painel.tarefas_remarcacoes (identificador, data_prevista_antes, data_prevista_depois, "
                    "data_fatal_antes, data_fatal_depois, fatal_mudou, dias, tipo, responsaveis, situacao, titulo, processo, "
                    "detectado_em, origem) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'planilhas')",
                    (e["identificador"], br(e.get("prevista_antes")), br(e.get("prevista_depois")), br(e.get("fatal_antes")),
                     br(e.get("fatal_depois")), bool(e.get("fatal_mudou")), e.get("dias"), e.get("tipo"),
                     e.get("responsavel"), e.get("situacao"), e.get("titulo"), e.get("processo"), detectado))
            print(f"3) Remarcações (histórico das planilhas): {len(eventos)} evento(s).")
        else:
            print("3) Remarcações: histórico não encontrado — pulei.")
        con.commit()
    print("\nPronto.")


if __name__ == "__main__":
    main()
