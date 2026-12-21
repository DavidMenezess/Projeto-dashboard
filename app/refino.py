"""
refino.py
Última etapa do cálculo do painel: padroniza e completa os números antes de
gravá-los em painel.cache_painel. Tudo aqui corrige problemas de CADASTRO do
ProJuris que distorciam os gráficos (ver relatório de qualidade dos dados):

  - Área do direito: "Civil" = "Cível", "Criminal" = "Penal"; quando a área não
    foi preenchida (91% dos processos cadastrados desde 2024), ela é ESTIMADA pela
    Justiça, pelo órgão e pelo assunto — e marcada como estimada.
  - Tipos de tarefa: "Manifestação (5 dias)", "Manifestação (15 dias)" e
    "Manifestação" viram a família "Manifestação"; espaços e maiúsculas sobrando
    deixam de criar tipos duplicados.
  - Assuntos: "CUMPRIMENTO DE SENTENÇA" = "Cumprimento de sentença", sem os códigos.
  - Clientes: o mesmo cliente cadastrado com nomes ligeiramente diferentes
    ("LTDA" x "LTDA.", com/sem acento) é somado numa linha só.
  - Valor da causa: mediana e quantos valores são só preenchimento (até R$ 1).
  - Processos "Ativos": faixa de tempo desde o último andamento.
"""
from __future__ import annotations

import re
import statistics
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime

# ---------------------------------------------------------------------------
# Texto
# ---------------------------------------------------------------------------
SIGLAS = {"CPC", "CLT", "STJ", "STF", "TST", "MPT", "TAC", "ACP", "IRPJ", "INSS", "ICMS", "ISS", "PIS",
          "CSLL", "IDPJ", "TRT", "TRF", "TJ", "MTE", "PJE", "OAB", "CNJ", "CDC", "LTDA", "ME", "EPP", "SA",
          "RPV", "FGTS", "DPVAT", "IPTU", "IPVA", "ITBI", "ITCMD", "INPI", "ANS", "SUS", "CNH", "CPF", "CNPJ"}
MINUSCULAS = {"de", "da", "do", "das", "dos", "e", "em", "a", "o", "as", "os", "ao", "à", "para", "por", "com", "no", "na"}


def limpar(texto) -> str:
    return re.sub(r"\s+", " ", str(texto or "").replace("\t", " ")).strip()


def sem_acento(texto: str) -> str:
    return unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode("ascii")


def chave(texto) -> str:
    """Forma de comparação: sem acento, minúscula, só letras/números."""
    return re.sub(r"[^a-z0-9]+", " ", sem_acento(limpar(texto)).lower()).strip()


def capitalizar(texto: str) -> str:
    """'CUMPRIMENTO DE SENTENÇA' -> 'Cumprimento de sentença' (mantém siglas)."""
    texto = limpar(texto)
    letras = [c for c in texto if c.isalpha()]
    if not letras or sum(c.isupper() for c in letras) / len(letras) < 0.7:
        return texto[:1].upper() + texto[1:] if texto else texto
    palavras = []
    originais = texto.split(" ")
    for i, p in enumerate(texto.lower().split(" ")):
        nucleo = re.sub(r"[^\wÀ-ÿ]", "", p)
        if nucleo.upper() in SIGLAS or (len(nucleo) <= 4 and len(originais) <= 2 and originais[i].isupper()):
            palavras.append(p.upper())
        elif i == 0:
            palavras.append(p[:1].upper() + p[1:])
        else:
            palavras.append(p)
    return " ".join(palavras)


def _grafia_mais_comum(contagem: Counter) -> str:
    """Entre grafias equivalentes, a mais usada (empate: a que tem acento/minúsculas)."""
    acentuadas = {k: n for k, n in contagem.items() if not k.isascii()}
    opcoes = acentuadas or contagem  # "Balcão Virtual" ganha de "Balcao Virtual", mesmo sendo menos usada
    return max(opcoes.items(), key=lambda kv: (kv[1], -sum(c.isupper() for c in kv[0])))[0]


# ---------------------------------------------------------------------------
# Área do direito
# ---------------------------------------------------------------------------
AREA_CANONICA = {
    "civil": "Cível", "civel": "Cível", "consumidor": "Cível",
    "criminal": "Penal", "penal": "Penal",
    "tributario": "Tributária", "tributaria": "Tributária",
    "previdenciario": "Previdenciário", "previdenciaria": "Previdenciário",
    "trabalhista": "Trabalhista", "trabalho": "Trabalhista",
    "familia": "Família", "administrativa": "Administrativa", "administrativo": "Administrativa",
    "comercial": "Comercial", "empresarial": "Comercial",
}

# Ordem importa: a primeira regra que bater vale.
REGRAS_AREA = [
    ("Trabalhista", r"trabalh|\btrt ?\d|\bmpt\b|\btst\b|verbas rescis|\bclt\b"),
    ("Família", r"famil|alimentos|divorci|guarda|inventari|partilha|uniao estavel|arrolamento|curatela|interdica|sucesso"),
    ("Penal", r"crimin|penal|\bcrime|inquerito|habeas corpus"),
    ("Tributária", r"fiscal|tribut|imposto|contribuic|cofins|irpj|icms|\biss\b|divida ativa|\bpis\b|csll|iptu|ipva"),
    ("Previdenciário", r"previd|\binss\b|aposentad|auxilio doenca|beneficio assistencial"),
    ("Administrativa", r"fazenda publica|improbidade|licitac|servidor publico|concurso publico|administrativ"),
]
JUSTICA_ESTADUAL = re.compile(r"estad|\btj ?[a-z]{2}\b|tj [a-z]{2}|comarca|vara civel|juizado|civel|consumo")


def area_canonica(area) -> str:
    k = chave(area)
    return AREA_CANONICA.get(k, limpar(area)) if k else ""


def estimar_area(justica, orgao, assunto) -> str:
    texto = chave(" ".join(filter(None, [limpar(justica), limpar(orgao), limpar(assunto)])))
    if not texto:
        return ""
    for area, padrao in REGRAS_AREA:
        if re.search(padrao, texto):
            return area
    if JUSTICA_ESTADUAL.search(texto):
        return "Cível"
    return ""  # Justiça Federal/tribunais superiores sem pista: fica "Não informado"


# ---------------------------------------------------------------------------
# Tipos de tarefa e assuntos
# ---------------------------------------------------------------------------
SUFIXO_TIPO = re.compile(r"\s*\((?:\d+\s*dias?|art\.?[^)]*|\d+)\)\s*", re.IGNORECASE)


def chave_familia_tipo(tipo) -> str:
    # singular e plural juntos ("Providência" = "Providências")
    return " ".join(re.sub(r"(?<=[a-z]{3})s$", "", p) for p in chave(SUFIXO_TIPO.sub(" ", limpar(tipo))).split())


def mapa_familias_tipo(contagens: Counter) -> dict[str, str]:
    """{tipo original: nome da família}. O nome é a grafia mais usada, sem o sufixo de prazo."""
    grafias = defaultdict(Counter)
    for tipo, n in contagens.items():
        grafias[chave_familia_tipo(tipo)][capitalizar(SUFIXO_TIPO.sub(" ", limpar(tipo)).strip())] += n
    nome = {k: _grafia_mais_comum(c) for k, c in grafias.items() if k}
    return {tipo: nome.get(chave_familia_tipo(tipo), limpar(tipo)) for tipo in contagens}


def agrupar(contagem: dict, mapa: dict) -> dict:
    saida = Counter()
    for k, n in (contagem or {}).items():
        saida[mapa.get(k, limpar(k))] += int(n)
    return dict(saida.most_common())


def assunto_canonico(assunto) -> str:
    texto = limpar(assunto)
    if " / " in texto:  # "DIREITO TRIBUTÁRIO (14) / Impostos (5916) / IRPJ (5933)" -> o mais específico
        texto = texto.split(" / ")[-1]
    texto = re.sub(r"\s*\(\d+\)\s*", " ", texto).strip()
    return capitalizar(texto)


# ---------------------------------------------------------------------------
# Datas
# ---------------------------------------------------------------------------
def _data_br(texto):
    try:
        return datetime.strptime(str(texto), "%d/%m/%Y").date()
    except (TypeError, ValueError):
        return None


FAIXAS_MOVIMENTO = ["Em movimento (até 90 dias)", "90 a 120 dias", "4 a 12 meses", "Mais de 1 ano", "Sem andamento registrado"]


def faixa_movimento(dias) -> str:
    if dias is None:
        return FAIXAS_MOVIMENTO[4]
    if dias < 90:
        return FAIXAS_MOVIMENTO[0]
    if dias <= 120:
        return FAIXAS_MOVIMENTO[1]
    if dias <= 365:
        return FAIXAS_MOVIMENTO[2]
    return FAIXAS_MOVIMENTO[3]


# ---------------------------------------------------------------------------
# Blocos
# ---------------------------------------------------------------------------
def refinar_tarefas(tarefas: dict) -> None:
    todos_tipos = Counter()
    for dados in (tarefas.get("por_ano") or {}).values():
        for k, n in (dados.get("tipo_counts") or {}).items():
            todos_tipos[k] += int(n)
    for t in tarefas.get("detalhamento") or []:
        if t.get("tipo"):
            todos_tipos[t["tipo"]] += 1
    mapa = mapa_familias_tipo(todos_tipos)
    tarefas["familia_tipo"] = mapa  # o painel usa para filtrar a lista ao clicar numa barra

    for dados in (tarefas.get("por_ano") or {}).values():
        dados["tipos_distintos_original"] = len(dados.get("tipo_counts") or {})
        for campo in ("tipo_counts", "tipo_counts_processual", "tipo_counts_atendimento", "tipo_counts_outras"):
            if campo in dados:
                dados[campo] = agrupar(dados[campo], mapa)

    for dados in (tarefas.get("indicadores_por_ano") or {}).values():
        assuntos = Counter()
        for k, n in (dados.get("area_direito_counts") or {}).items():
            assuntos[chave(assunto_canonico(k))] += int(n)
        grafias = defaultdict(Counter)
        for k, n in (dados.get("area_direito_counts") or {}).items():
            grafias[chave(assunto_canonico(k))][assunto_canonico(k)] += int(n)
        dados["assunto_counts"] = {_grafia_mais_comum(grafias[k]): n for k, n in assuntos.most_common(10)}
        if dados.get("criador_counts"):
            dados["criador_counts"] = agrupar(dados["criador_counts"], {})


def refinar_processos(processos: dict, brutos: dict[str, dict], hoje: date) -> dict[str, str]:
    """Devolve {identificador: área final} para os outros blocos usarem a mesma área."""
    areas_finais = {}
    contagem, estimadas = Counter(), Counter()
    faixas = Counter()
    valores, placeholders = [], 0
    for p in processos.get("lista") or []:
        ident = p.get("identificador")
        bruto = brutos.get(ident, {})
        area = area_canonica(p.get("area"))
        estimada = False
        if not area:
            area = estimar_area(bruto.get("justica") or p.get("justica"),
                                bruto.get("orgao_julgador") or bruto.get("orgao"), p.get("assunto"))
            estimada = bool(area)
        p["area"] = area
        p["area_estimada"] = estimada
        areas_finais[ident] = area
        contagem[area or "Não informado"] += 1
        if estimada:
            estimadas[area] += 1

        ultimo = _data_br(p.get("data_ultimo_andamento"))
        dias = (hoje - ultimo).days if ultimo else None
        p["dias_sem_andamento"] = dias
        p["faixa_movimento"] = faixa_movimento(dias)
        if p.get("situacao") == "Ativo":
            faixas[p["faixa_movimento"]] += 1

        v = p.get("valor_causa")
        if v is not None:
            if float(v) <= 1:
                placeholders += 1
                p["valor_causa_suspeito"] = True
            elif not p.get("valor_causa_suspeito"):
                valores.append(float(v))

    processos["area_counts"] = dict(contagem.most_common())
    processos["area_estimada_counts"] = dict(estimadas.most_common())
    processos["area_estimada_total"] = sum(estimadas.values())
    processos["faixa_movimento_ativos"] = {f: faixas.get(f, 0) for f in FAIXAS_MOVIMENTO}
    processos["valor_mediana"] = round(statistics.median(valores), 2) if valores else None
    processos["valor_qtd_validos"] = len(valores)
    processos["valor_total_validos"] = round(sum(valores), 2)
    processos["valor_qtd_placeholder"] = placeholders
    processos["qtd_valores_suspeitos"] = sum(1 for p in processos.get("lista") or [] if p.get("valor_causa_suspeito"))
    polos = processos.get("polo_counts") or {}
    identificados = sum(v for k, v in polos.items() if k != "Não identificado")
    processos["pct_autor_identificados"] = round(100 * polos.get("Polo Ativo (Autor)", 0) / identificados) if identificados else None
    processos["polo_identificados"] = identificados
    return areas_finais


def refinar_parados(parados: dict, areas: dict[str, str]) -> None:
    for bloco in ("todos", "recentes", "cronicos"):
        b = parados.get(bloco)
        if not b:
            continue
        for p in b.get("lista") or []:
            area = areas.get(p.get("identificador"))
            p["area"] = area if area is not None else area_canonica(p.get("area"))
        b["area_counts"] = dict(Counter(p["area"] or "Não informado" for p in b.get("lista") or []).most_common())


CHAVE_CLIENTE_SUFIXOS = re.compile(r"\b(ltda|eireli|me|epp|s a|sa|s c|sc|cia|limitada|mei)\b")


def chave_cliente(nome) -> str:
    k = CHAVE_CLIENTE_SUFIXOS.sub(" ", chave(nome))
    k = re.sub(r"\b([a-z]) (?=[a-z]\b)", r"\1", k)  # "a r de almeida" -> "ar de almeida"
    return re.sub(r"\s+", " ", k).strip()


def _maioria(valores, padrao):
    c = Counter(v for v in valores if v)
    return c.most_common(1)[0][0] if c else padrao


def refinar_clientes(clientes: dict, areas: dict[str, str]) -> None:
    grupos = defaultdict(list)
    for c in clientes.get("lista") or []:
        grupos[chave_cliente(c["nome"]) or c["nome"]].append(c)

    lista = []
    for membros in grupos.values():
        membros.sort(key=lambda c: c.get("total_processos", 0), reverse=True)
        base = dict(membros[0])
        processos, vistos = [], set()
        parados, vistos_parados = [], set()
        tarefas = 0
        for m in membros:
            tarefas += m.get("total_tarefas") or 0
            for p in m.get("processos") or []:
                if p.get("identificador") not in vistos:
                    vistos.add(p.get("identificador"))
                    processos.append(p)
            for p in m.get("processos_parados") or []:
                if p.get("processo") not in vistos_parados:
                    vistos_parados.add(p.get("processo"))
                    parados.append(p)
        for p in processos:
            if p.get("identificador") in areas:
                p["area"] = areas[p["identificador"]]
        datas = [d for d in (_data_br(p.get("data_ultimo_andamento")) for p in processos) if d]
        base.update({
            "nome": base["nome"],
            "nomes_alternativos": [m["nome"] for m in membros[1:]],
            "processos": processos,
            "processos_parados": parados,
            "total_processos": len(processos),
            "total_processos_parados": len(parados),
            "total_tarefas": tarefas,
            "polo": _maioria([p.get("polo") for p in processos + parados if p.get("polo") != "Não identificado"],
                             "Não identificado"),
            "area_principal": _maioria([p.get("area") for p in processos], "Não informado"),
            "situacao_predominante": _maioria([p.get("situacao") for p in processos], "Não informado"),
            "estados": sorted({p.get("estado") for p in processos if p.get("estado")}),
            "ultimo_andamento": max(datas).strftime("%d/%m/%Y") if datas else None,
        })
        lista.append(base)

    lista.sort(key=lambda c: c["total_processos"], reverse=True)
    clientes["lista"] = lista
    clientes["total_clientes"] = len(lista)
    clientes["clientes_unificados"] = sum(len(m) - 1 for m in grupos.values() if len(m) > 1)
    clientes["clientes_com_processo_parado"] = sum(1 for c in lista if c["total_processos_parados"] > 0)
    clientes["clientes_ativos"] = sum(1 for c in lista if any(p.get("situacao") == "Ativo" for p in c["processos"]))
    # Gráficos da aba Clientes contam CLIENTES (antes misturava pares cliente-processo).
    clientes["area_counts"] = dict(Counter(c["area_principal"] for c in lista).most_common())
    clientes["polo_counts"] = dict(Counter(c["polo"] for c in lista).most_common())


def refinar(resultados: dict, processos_brutos: list[dict], hoje: date | None = None) -> None:
    """Aplica todos os refinamentos sobre os blocos calculados (altera no lugar)."""
    hoje = hoje or date.today()
    brutos = {p["identificador"]: p for p in processos_brutos}
    areas = {}
    if "processos" in resultados:
        areas = refinar_processos(resultados["processos"], brutos, hoje)
    if "tarefas" in resultados:
        refinar_tarefas(resultados["tarefas"])
    if "processos_parados" in resultados:
        refinar_parados(resultados["processos_parados"], areas)
    if "clientes" in resultados:
        refinar_clientes(resultados["clientes"], areas)


def ler_processos_brutos(con) -> list[dict]:
    with con.cursor() as cur:
        cur.execute("SELECT identificador, justica, orgao, orgao_julgador FROM painel.processos")
        return [dict(zip(("identificador", "justica", "orgao", "orgao_julgador"), linha)) for linha in cur.fetchall()]
