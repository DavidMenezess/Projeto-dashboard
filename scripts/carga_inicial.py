"""
CARGA INICIAL: ProJuris -> Neon (roda uma vez, no seu PC, sem limite de tempo).

Pré-requisitos no arquivo .env (pasta C:\\projetos):
  PROJURIS_CLIENT_ID=...
  PROJURIS_CLIENT_SECRET=...
  NEON_DATABASE_URL=postgresql://...   (copiada do painel do Neon)
E o driver do Postgres:   pip install "psycopg[binary]"

Uso:
  python scripts\\carga_inicial.py                    (tudo, andamentos desde 2023)
  python scripts\\carga_inicial.py --desde 2022       (andamentos desde 2022)
  python scripts\\carga_inicial.py --etapas tarefas   (só uma etapa: processos, detalhes, tarefas, andamentos)

Somente CONSULTA o ProJuris. Pode ser rodado de novo sem duplicar nada (atualiza o que já existe).
Nunca mostra o Client Secret, o token nem a senha do banco.
"""
import argparse
import os
import sys
import time
from datetime import date

PASTA_PROJETO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PASTA_PROJETO)
sys.path.insert(0, os.path.join(PASTA_PROJETO, "scripts"))

from testar_projuris import ler_env  # noqa: E402

try:
    from app.projuris import banco, sync  # noqa: E402
    from app.projuris.cliente import ClienteProjuris  # noqa: E402
except ModuleNotFoundError as erro:
    sys.exit(f"Falta instalar um pacote ({erro.name}). Rode:  pip install \"psycopg[binary]\"")


def barra(rotulo):
    estado = {"lidos": 0, "t0": time.time()}

    def progresso(qtd, total):
        estado["lidos"] += qtd
        print(f"\r   {rotulo}: {estado['lidos']}/{total or '?'}  ({time.time() - estado['t0']:.0f}s)", end="", flush=True)
    return progresso


def mostrar(resultado):
    print()
    if resultado["ok"]:
        print(f"   OK — {resultado['registros']} registros. {resultado.get('mensagem') or ''}")
    else:
        print(f"   FALHOU — {resultado['mensagem']}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--desde", type=int, default=2023, help="ano inicial dos andamentos (padrão 2023)")
    parser.add_argument("--ate", type=int, default=None, help="ano final dos andamentos (padrão: ano atual)")
    parser.add_argument("--etapas", default="processos,detalhes,tarefas,andamentos")
    args = parser.parse_args()
    etapas = [e.strip() for e in args.etapas.split(",")]

    env = ler_env(os.path.join(PASTA_PROJETO, ".env"))
    if not env.get("NEON_DATABASE_URL"):
        sys.exit("NEON_DATABASE_URL não encontrada no .env. Copie a connection string do Neon para lá.")
    cliente = ClienteProjuris(env.get("PROJURIS_CLIENT_ID", ""), env.get("PROJURIS_CLIENT_SECRET", ""))
    url = env["NEON_DATABASE_URL"]
    with banco.conectar(url):
        pass  # só confere se a conexão funciona
    print("Conectado ao Neon e ao ProJuris.\n")
    t0 = time.time()

    if "processos" in etapas:
        print("1) Processos (listagem com cliente, polo e responsáveis)")
        mostrar(sync.sincronizar_processos(cliente, url, barra("processos"), max_detalhes_individuais=0))
    if "detalhes" in etapas:
        print("2) Dados completos dos processos (área, valor, distribuição...) — a mais lenta, ~10 min")
        mostrar(sync.sincronizar_detalhes(cliente, url, 0, None, barra("processos completos")))
    if "tarefas" in etapas:
        print("3) Tarefas")
        mostrar(sync.sincronizar_tarefas(cliente, url, barra("tarefas")))
    if "andamentos" in etapas:
        print(f"4) Andamentos desde {args.desde} (um ano por vez)")
        hoje = date.today()
        for ano in range(args.desde, (args.ate or hoje.year) + 1):
            fim = date(ano, 12, 31) if ano < hoje.year else hoje
            mostrar(sync.sincronizar_andamentos(cliente, url, data_inicio=date(ano, 1, 1), data_fim=fim,
                                                progresso=barra(f"andamentos {ano}"), etapa=f"carga_andamentos_{ano}"))

    with banco.conectar(url) as con, con.cursor() as cur:
        print("\nTotais no Neon:")
        for tabela in ("processos", "tarefas", "andamentos"):
            cur.execute(f"SELECT count(*) FROM painel.{tabela}")
            print(f"   {tabela:12s} {cur.fetchone()[0]}")
    print(f"\nConcluído em {(time.time() - t0) / 60:.1f} min. ({cliente.chamadas} chamadas ao ProJuris)")


if __name__ == "__main__":
    main()
