"""
Diagnóstico de login: mostra em QUAL banco a API procura os usuários e confere
se a senha digitada bate com a guardada lá. Não mostra senha, hash nem endereço do banco.

Uso (na pasta C:\\projetos):   python -m scripts.testar_login
"""
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.config import settings  # noqa: E402
from app.database import SessionLocal, Usuario  # noqa: E402
from app.auth import verificar_senha, gerar_chave_login  # noqa: E402

url = settings.url_banco_usuarios
print("Banco de usuários usado pela API:", "NEON (Postgres)" if url.startswith("postgresql") else f"SQLite local ({url})")
nome = input("Nome: ").strip()
sobrenome = input("Sobrenome: ").strip()
chave = gerar_chave_login(nome, sobrenome)
sessao = SessionLocal()
usuario = sessao.query(Usuario).filter(Usuario.chave_login == chave).first()
if not usuario:
    print(f"Usuário '{chave}' NÃO encontrado nesse banco.")
else:
    print(f"Usuário '{chave}' encontrado (tipo: {usuario.tipo}, ativo: {usuario.ativo}).")
    senha = getpass.getpass("Senha (não aparece na tela): ")
    print(f"A senha tem {len(senha)} caractere(s).")
    print("RESULTADO:", "SENHA CORRETA" if verificar_senha(senha, usuario.senha_hash) else "senha NÃO confere")
sessao.close()
