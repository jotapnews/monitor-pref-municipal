"""Audio dos cards e do boletim (voz Antonio, pt-BR, +15%) — 100% na nuvem, gratis.

1o: edge-tts (voz neural pt-BR-AntonioNeural). Reserva: Piper (open source, roda no proprio
servidor) se o edge-tts falhar. Sempre le SO o texto oficial ja montado no card.
"""
import asyncio
import html
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

VOZ = "pt-BR-AntonioNeural"
VELOCIDADE = "+15%"
MAX_CARACTERES = 3200  # ~3 minutos de fala

PIPER_VOZ = "pt_BR-faber-medium"
PIPER_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main/pt/pt_BR/faber/medium/"

_LINHAS_FORA = re.compile(
    r"^(ID:|Link oficial|📥|🔗|Postado no grupo|Observação|Conferir no TCE|https?://|<i>Resumo automático|"
    r"Resumo automático do lote|Sempre confira)", re.I)
_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF⬀-⯿️‍]")


def texto_para_fala(texto_html: str) -> str:
    """Limpa o texto do card para leitura em voz: tira HTML, links, emojis e troca simbolos por palavras."""
    t = re.sub(r"<[^>]+>", "", texto_html or "")
    t = html.unescape(t)
    linhas = []
    for ln in t.splitlines():
        s = ln.strip()
        if not s or _LINHAS_FORA.match(_EMOJI.sub("", s).strip()):
            continue
        linhas.append(s)
    t = "\n".join(linhas)
    t = re.sub(r"https?://\S+", "", t)
    t = _EMOJI.sub("", t)
    trocas = [  # (padrao regex, troca)
        (r"\bn[º°]\s*", "número "), (r"\bN[º°]\s*", "número "), (r"→", " até "), (r"≈", " cerca de "),
        (r"/dia\b", " por dia"), (r"/mês\b", " por mês"), (r"~", "cerca de "), (r"\|", ", "), (r"[—–]", ", "),
        (r"\bJUNQ\b", "Junqueirópolis"), (r"\bJP\b", "J P"),
        (r"\bTCE-SP\b", "Tribunal de Contas do Estado"), (r"\bPNCP\b", "Portal Nacional de Contratações"),
        (r"\bCPF\b[^,.;]*", ""), (r"\*{3}[.\-*]*", ""), (r"\s*\(\+ ?\d+ valor\(es\)[^)]*\)", ""),
    ]
    for a, b in trocas:
        t = re.sub(a, b, t)
    # contrato 012/2026 -> 12 de 2026
    t = re.sub(r"(?<![/\d])0*(\d{1,4})/(\d{4})\b(?!/)", r"\1 de \2", t)  # nao mexe em datas dd/mm/aaaa
    t = re.sub(r"(\d{2}/\d{2}/\d{4})\s*-\s*(\d{1,2}):(\d{2})", r"\1 às \2 e \3", t)
    t = re.sub(r"[\[\]]", "", t)
    t = re.sub(r"\(es\)|\(s\)", "", t)
    t = re.sub(r"\s+,", ",", t)
    t = "\n".join(ln for ln in t.splitlines() if not re.match(r"^[^.]{0,60}:\s*$", ln.strip()))
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\s*\n\s*", ".\n", t)
    t = re.sub(r"([.!?:,])\.", r"\1", t)
    t = re.sub(r"\.{2,}", ".", t)
    if len(t) > MAX_CARACTERES:
        corte = t.rfind(".", 0, MAX_CARACTERES)
        t = t[: corte + 1 if corte > 0 else MAX_CARACTERES] + "\nO restante está no texto do grupo."
    return t.strip()


def _gerar_edge(texto: str, destino: str) -> bool:
    try:
        import edge_tts  # type: ignore
    except ImportError:
        print("[audio] edge-tts nao instalado")
        return False

    async def _go() -> None:
        com = edge_tts.Communicate(texto, VOZ, rate=VELOCIDADE)
        await com.save(destino)

    try:
        asyncio.run(_go())
        return os.path.exists(destino) and os.path.getsize(destino) > 1000
    except Exception as e:
        print(f"[audio] edge-tts falhou: {e}")
        return False


def _gerar_piper(texto: str, destino_mp3: str) -> bool:
    """Reserva open source: instala o Piper e baixa a voz so quando precisa."""
    try:
        base = os.path.join(tempfile.gettempdir(), "piper_voz")
        os.makedirs(base, exist_ok=True)
        modelo = os.path.join(base, PIPER_VOZ + ".onnx")
        for ext in (".onnx", ".onnx.json"):
            alvo = os.path.join(base, PIPER_VOZ + ext)
            if not os.path.exists(alvo):
                urllib.request.urlretrieve(PIPER_URL + PIPER_VOZ + ext, alvo)
        try:
            import piper  # type: ignore  # noqa: F401
        except ImportError:
            subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "piper-tts"], check=True, timeout=300)
        wav = destino_mp3[:-4] + ".wav"
        subprocess.run([sys.executable, "-m", "piper", "-m", modelo, "-f", wav, "--length-scale", "0.87"],
                       input=texto.encode("utf-8"), check=True, timeout=300)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", wav, "-b:a", "64k", destino_mp3],
                       check=True, timeout=120)
        return os.path.exists(destino_mp3) and os.path.getsize(destino_mp3) > 1000
    except Exception as e:
        print(f"[audio] Piper falhou: {e}")
        return False


def gerar_audio(texto_html: str) -> Optional[str]:
    """Devolve o caminho de um MP3 com o texto lido pela voz Antonio (ou Piper de reserva)."""
    fala = texto_para_fala(texto_html)
    if not fala:
        return None
    destino = os.path.join(tempfile.gettempdir(), f"jp_audio_{os.getpid()}_{abs(hash(fala)) % 10**8}.mp3")
    if _gerar_edge(fala, destino) or _gerar_piper(fala, destino):
        return destino
    return None


_DIAS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]
_MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro",
          "outubro", "novembro", "dezembro"]


def _sem_numeros(t: str) -> str:
    """Tira numero de edital/edicao/contrato/processo: o boletim conta o CONTEUDO, nao o numero."""
    t = re.sub(r"\s*(?:,\s*)?(?:n[º°o]\.?|número)\s*[\d][\w\.\-/]*", "", t, flags=re.I)
    t = re.sub(r"\b(?:Lei|Processo|Pregão Eletrônico|Edital|Edição|Contrato|Termo Aditivo)\s+(?=[,.;)]|$)", lambda m: m.group(0), t)
    t = re.sub(r"\s{2,}", " ", t)
    return t.strip(" ,;")


def _linha(resumo: str, *rotulos: str) -> str:
    for ln in resumo.splitlines():
        limpo = _EMOJI.sub("", ln).strip()
        for r in rotulos:
            if limpo.lower().startswith(r.lower()):
                return limpo[len(r):].strip(" :")
    return ""


def _normal(t: str) -> str:
    """Texto em MAIUSCULAS vira frase normal (siglas curtas ficam)."""
    letras = [c for c in t if c.isalpha()]
    # trechos com 3+ palavras seguidas em MAIUSCULAS viram minusculas
    t = re.sub(r"\b(?:[A-ZÀ-Ú]{2,}[\s,/()-]+){2,}[A-ZÀ-Ú]{2,}\b", lambda m: m.group(0).lower(), t)
    if letras and sum(c.isupper() for c in letras) / len(letras) > 0.6:
        t = t.lower()
    for cid in ("Junqueirópolis", "Dracena", "Tupi Paulista", "Adamantina", "Irapuru", "Paulicéia", "Panorama",
                "Pacaembu", "Ouro Verde", "São Paulo", "Brasília", "Alta Paulista", "Natal", "Papai Noel"):
        t = re.sub(rf"\b{cid}\b", cid, t, flags=re.I)
        for sig in ("ppais", "sus", "inss", "alesp", "tea", "inmet", "youtube", "facebook", "cras", "ubs"):
            t = re.sub(rf"\b{sig}\b", sig.upper() if len(sig) <= 5 else sig.capitalize(), t)
    return t


def _primeira_frase(t: str, limite: int = 220) -> str:
    t = re.sub(r"\s+", " ", t or "").strip()
    m = re.search(r"^(.{30,}?[a-z0-9)])[.;](?:\s|$)", t)
    t = m.group(1) if m else t
    if len(t) > limite:
        t = t[:limite].rsplit(" ", 1)[0].rstrip(" ,;-–") + "…"
    return t


def _verbo_ato(t: str) -> str:
    """'Fica nomeado o Vereador X' -> 'nomeou o vereador X' (sem CPF/RG)."""
    t = re.sub(r"^.*?(?=\b(Fica|Ficam|Dispõe|Este Ato|Autoriza|Nomeia|Designa|Concede|Abona)\b)", "", t, flags=re.S)
    t = re.sub(r",?\s*portador[a]? d[oa] CPF[^,]*?(?:e d[oa] RG[^,]*)?(?:,|…|$)", ",", t)
    t = re.sub(r",\s*$", "", t)
    trocas = [(r"^Fica[m]? nomead[oa]s?", "nomeou"), (r"^Fica[m]? autorizad[oa]s? o deslocamento", "autorizou a viagem"),
              (r"^Fica[m]? autorizad[oa]s?", "autorizou"), (r"^Fica[m]? designad[oa]s?", "designou"),
              (r"^Fica[m]? abonad[oa]s?", "abonou"), (r"^Dispõe sobre", "tratou d"), (r"^Este Ato regulamenta", "regulamentou")]
    for a, b in trocas:
        if re.match(a, t):
            t = re.sub(a, b, t, count=1)
            break
    t = re.sub(r"^tratou d\s+(a|o|as|os)\b", lambda m: "tratou d" + m.group(1), t)
    return t


def _data_iso(t: str) -> str:
    return re.sub(r"(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})", lambda m: f"{m.group(3)}/{m.group(2)} às {int(m.group(4))}h{m.group(5)}", t)


def _cidade(it: Dict[str, Any]) -> str:
    blob = f"{it.get('etiqueta', '')} {it.get('tag_header', '')}".upper()
    if "DRACENA" in blob and "JUNQ" not in blob:
        return "Dracena"
    return "Junqueirópolis"


def _frase_item(it: Dict[str, Any]) -> Dict[str, Any]:
    """Uma ou mais frases contando O QUE o item diz (conteudo), com grupo e dados p/ 'em comum'."""
    tipo = str(it.get("id", "")).split("_")[0]
    res = str(it.get("resumo", ""))
    tit = re.sub(r"\s+", " ", str(it.get("titulo", ""))).strip()
    cid = _cidade(it)
    out: Dict[str, Any] = {"grupo": f"Prefeitura de {cid}", "frases": [], "prorrogacoes": [], "viagem": None}

    # tipos novos: cada um no grupo certo (nunca jogar chuva ou jornal debaixo de "Prefeitura")
    grupo_novo = {"tempo": f"Alertas — Tempo ({cid})", "chuva6h": f"Alertas — Tempo ({cid})",
                  "covnot": f"Imprensa — Saúde ({cid})", "srag": f"Alertas — Saúde (SUS, {cid})",
                  "saude": f"Prefeitura de {cid} — Saúde", "conc": f"Prefeitura de {cid} — Concursos",
                  "fed": f"Outros órgãos — Governo Federal ({cid})", "cv": f"Outros órgãos — Governo Federal ({cid})"}.get(tipo)
    if grupo_novo:
        out["grupo"] = grupo_novo
        fonte = str(it.get("fonte", "")).split(" (")[0]
        out["frases"].append((f"Segundo {fonte}: " if tipo == "covnot" and fonte else "") + tit.rstrip(".") + ".")
        return out

    if tipo == "ac":
        out["grupo"] = "Alertas oficiais"
        riscos = _linha(res, "Riscos")
        vig = _linha(res, "Vigência oficial")
        f = f"O INMET emitiu alerta de {tit.split('(')[0].strip().lower()}"
        if vig:
            f += f", válido de {_data_iso(vig)}"
        f += "."
        if riscos:
            f += " " + _primeira_frase(riscos, 200) + "."
        if it.get("_outros"):
            f += f" Há mais {it['_outros']} alerta(s) do INMET para os próximos dias."
        out["frases"].append(f)

    elif tipo == "do":
        out["grupo"] = f"Prefeitura de {cid} — Diário Oficial"
        linhas = res.splitlines()
        valores = []
        for k, ln in enumerate(linhas):
            m = re.match(r"^\s*•\s*(R\$\s*[\d\.]+,\d{2})\s*—\s*para:\s*(.+)$", ln)
            if m:
                emp = ""
                if k + 1 < len(linhas) and "🏢" in linhas[k + 1]:
                    emp = re.sub(r"\s*\|.*$", "", linhas[k + 1].split("🏢", 1)[1]).strip()
                valores.append((m.group(1), m.group(2).strip(), emp))
        atos = []
        for ln in linhas:
            m = re.match(r"^\s*•\s*([^R$][^—]{3,90}?)\s*—\s*(.{8,})$", ln)
            if m and "R$" not in ln:
                ato_limpo = re.sub(r"[=\-_~*#•·]{3,}", " ", m.group(2))
                ato_limpo = re.sub(r"\s+", " ", _sem_numeros(ato_limpo)).strip(" .:-")
                if len(re.findall(r"[A-Za-zÀ-ú]", ato_limpo)) >= 8:
                    atos.append(ato_limpo.lower())
        for valor, para, emp in valores[:4]:
            f = f"{para[:1].upper() + para[1:]}" + (f", com a empresa {emp}" if emp else "") + f", no valor de {valor}."
            out["frases"].append(_sem_numeros(f))
            if "prorrog" in para.lower():
                out["prorrogacoes"].append((valor, emp))
        if len(valores) > 4:
            out["frases"].append(f"E mais {len(valores) - 4} contratos com valores no Diário.")
        for a in list(dict.fromkeys(atos))[:2]:
            out["frases"].append(f"Também publicou: {a}.")
        if not out["frases"]:
            simples = _linha(res, "Em linguagem simples")
            out["frases"].append(simples + "." if simples else
                                 "Saiu edição nova do Diário Oficial; o resumo automático do PDF não ficou disponível, veja o PDF no grupo.")

    elif tipo == "pncp":
        orgao = _linha(res, "Órgão")
        eh_prefeitura = (not orgao) or bool(re.search(r"munic[ií]pio de|prefeitura", orgao, re.I))
        if eh_prefeitura:
            out["grupo"] = f"Prefeitura de {cid} — Licitações"
        else:  # outro orgao com sede na cidade (ex.: estadual): NUNCA atribuir a Prefeitura
            out["grupo"] = f"Outros órgãos públicos em {cid} — Licitações"
        obj = _linha(res, "Objeto") or _linha(res, "Em linguagem simples")
        obj = re.sub(r"^(objetivando|visando|tendo por objeto)\s+(a|o)?\s*", "", obj, flags=re.I)
        obj = re.split(r",?\s+(de acordo com|conforme|nos termos)", obj, flags=re.I)[0]
        tipo_l = "licitação" if "EDITAL" in it.get("etiqueta", "").upper() else (
            "ata de registro de preços" if "ATA" in it.get("etiqueta", "").upper() else "contrato")
        o = _normal(_primeira_frase(obj, 320))
        o = re.sub(r"\b(para|de|da|do|em) (A|O|As|Os)\b", lambda m: f"{m.group(1)} {m.group(2).lower()}", o)
        quem_abriu = "Abriu" if eh_prefeitura else f"O órgão {_normal(orgao).title()} abriu"
        f = f"{quem_abriu} {tipo_l} para {o[:1].lower() + o[1:]}"
        valor = it.get("valor_fmt") or ""
        f += f", no valor de {valor}." if valor else ". O valor não foi informado no portal."
        out["frases"].append(_sem_numeros(f))
        out["licitacao"] = True

    elif tipo == "via":
        out["grupo"] = "Câmara de Junqueirópolis — Viagens"
        quem = _linha(res, "Quem foi (oficial)") or _linha(res, "Vereador(es) em destaque")
        quem = re.sub(r"\s*\([^)]*\)", "", quem)
        if not quem or "relatório" in quem.lower():
            quem = "Um vereador (o nome está no relatório oficial)"
        onde = _linha(res, "Onde foi")
        periodo = _linha(res, "Período")
        gasto = _linha(res, "Gastou") or _linha(res, "Quanto custou ao município")
        plural = "," in quem or " e " in quem
        f = f"{quem} {'viajaram' if plural else 'viajou'} para {onde}"
        if periodo:
            pm = re.search(r"(\d{2}/\d{2}/\d{4}).*?(\d{2}/\d{2}/\d{4}).*?=\s*(\d+ dias?)", periodo)
            if pm:
                f += f", de {pm.group(1)} a {pm.group(2)}, {pm.group(3)}"
        f += "."
        if gasto:
            f += f" Custo: {gasto.replace('≈', 'cerca de')}." if gasto.startswith("R$") else f" Gastou {gasto}."
        out["frases"].append(_sem_numeros(f))
        vm = re.search(r"R\$\s*[\d\.]+,\d{2}", gasto or "")
        out["viagem"] = vm.group(0) if vm else None

    elif tipo == "lei":
        out["grupo"] = "Câmara de Junqueirópolis — Atos"
        oficial = _linha(res, "Resumo oficial") or _linha(res, "Texto oficial")
        oficial = re.sub(r"^.*?Autoria:\s*\S+(?:\s*\([^)]*\))?\s*", "", oficial)
        acao = _verbo_ato(_primeira_frase(oficial, 260))
        out["frases"].append(_sem_numeros(f"A Câmara {acao[:1].lower() + acao[1:]}."))

    elif tipo == "ig":
        out["grupo"] = "Redes sociais dos políticos"
        quem = re.sub(r"\s*\(.*$", "", tit.split(" publicou")[0])
        leg = _resumo_curto(str(it.get("ig_legenda", "")), 200)
        out["frases"].append(f"{quem} postou no Instagram: {leg}" if leg else f"{quem} fez um post novo no Instagram.")

    elif tipo == "alr":
        out["grupo"] = "Para investigar (não é acusação)"
        fatos = [ln.strip("• ").strip() for ln in res.splitlines() if ln.startswith("•")][:3]
        out["frases"].append(f"Vale olhar: {tit}. " + "; ".join(fatos) + ".")

    elif tipo == "prop":
        out["grupo"] = "Câmara de Junqueirópolis — Projetos"
        sit = str(it.get("prop_situacao", ""))
        autor = str(it.get("prop_autor", "")) or "autor não informado"
        autor = {"Executivo": "do Executivo, a Prefeitura"}.get(autor, f"de {autor}")
        tipo_nome = re.sub(r"\s*n[º°].*$", "", tit.split(" — ")[0]).strip().lower()
        assunto = str(it.get("prop_assunto", "")).rstrip(".…")
        if "NOVO PROJETO" in str(it.get("etiqueta", "")):
            f = f"Chegou à Câmara {tipo_nome} {autor}: {assunto[:1].lower() + assunto[1:]}."
        else:
            f = f"{sit}: {tipo_nome} {autor}, que {assunto[:1].lower() + assunto[1:]}."
        explica = str(it.get("prop_explica", "")).split(";")[0].strip()
        if explica:
            f = f.rstrip(".") + f". Na prática: {explica}."
        out["frases"].append(_sem_numeros(f))

    elif tipo in ("tce", "tcep"):
        out["grupo"] = f"Prefeitura de {cid} — Gastos (Tribunal de Contas)"
        mes = re.search(r"—\s*([A-Za-zçÇ]+)/(\d{4})", tit)
        total = re.search(r"Total PAGO no mês:\s*(R\$\s*[\d\.]+,\d{2})", res)
        destinos = [re.sub(r"\s+", " ", d).strip().title() for d in re.findall(r"^\d\.\s*([^:]+):", res, re.M)][:3]
        if mes and total:
            f = f"Em {mes.group(1).lower()}, a Prefeitura pagou {total.group(1)}"
            if destinos:
                f += ". Os maiores destinos foram: " + ", ".join(destinos)
            out["frases"].append(f + ".")
        else:
            out["frases"].append(_sem_numeros(tit) + ".")

    else:  # noticias oficiais (pv), chuva, vento, covid e outros: manchete oficial
        if "CÂMARA" in it.get("etiqueta", "").upper() or "VEREADOR" in it.get("etiqueta", "").upper():
            out["grupo"] = "Câmara de Junqueirópolis — Notícias"
        manchete = tit
        meio = manchete[: len(manchete) // 2].strip()
        if len(meio) > 30 and manchete.count(meio[:30]) > 1:
            manchete = manchete[: manchete.find(meio[:30], 1)].strip()
        simples = _linha(res, "Em linguagem simples")
        out["frases"].append(_sem_numeros(_primeira_frase(manchete, 200).rstrip(".") + "." +
                                          (f" {simples}" if simples and "consulte" not in simples.lower() else "")))
    return out


def _quando_data(d: str, agora: datetime) -> str:
    try:
        dt = datetime.strptime(d[:10], "%d/%m/%Y")
    except Exception:
        return "data não informada pelo site"
    dias = (agora.date() - dt.date()).days
    return "hoje" if dias <= 0 else ("ontem" if dias == 1 else f"há {dias} dias")


def _dia_falado(d: str, agora: datetime) -> str:
    """'Hoje, dia 13' / 'Ontem, dia 12' / 'Dia 10' / 'Dia 10/11' (mais de uma semana)."""
    try:
        dt = datetime.strptime(d[:10], "%d/%m/%Y")
    except Exception:
        return "Sem data"
    dias = (agora.date() - dt.date()).days
    if dias <= 0:
        return f"Hoje, dia {dt.day}"
    if dias == 1:
        return f"Ontem, dia {dt.day}"
    return f"Dia {dt.day}" if dias <= 7 else f"Dia {dt:%d/%m}"


def _na_janela(n: Dict[str, Any], agora: datetime, horas: int) -> Optional[datetime]:
    """Menos de 24 h: o que CHEGOU nesse tempo (hora em que o bot viu). 24 h ou mais: pela data de publicacao."""
    try:
        pub = datetime.strptime(str(n.get("data", ""))[:10], "%d/%m/%Y")
    except Exception:
        return None
    if horas < 24:
        try:
            visto = datetime.strptime(str(n.get("visto_em", ""))[:16], "%d/%m/%Y %H:%M")
        except Exception:
            return None
        return pub if visto >= agora.replace(tzinfo=None) - timedelta(hours=horas) else None
    return pub if pub.date() >= (agora.replace(tzinfo=None) - timedelta(hours=horas)).date() else None


_ARTIGO_FONTE = {"Folha Regional": "a Folha Regional", "Alta Paulista News": "o Alta Paulista News",
                 "Alta Paulista JÁ": "o Alta Paulista JÁ", "Panorama da Notícia": "o Panorama da Notícia"}


def _fonte_falada(fonte: str) -> str:
    if fonte.startswith("G1"):
        return "o G1"
    return _ARTIGO_FONTE.get(fonte, fonte)


def _bloco_regiao(state: Dict[str, Any], agora: datetime, horas: int, so_cidade: str = "",
                  por_cidade: int = 3) -> List[str]:
    """Noticias OFICIAIS das prefeituras da regiao no periodo (data real da noticia)."""
    limite = agora.date() - timedelta(days=max(1, horas // 24))
    por: Dict[str, List[Dict[str, Any]]] = {}
    ultima: Dict[str, datetime] = {}
    for n in state.get("regiao_news", []):
        if so_cidade and n.get("cidade") != so_cidade:
            continue
        try:
            dt = datetime.strptime(n.get("data", ""), "%d/%m/%Y")
        except Exception:
            continue
        cid = n.get("cidade", "")
        if cid not in ultima or dt > ultima[cid]:
            ultima[cid] = dt
        if dt.date() >= limite:
            por.setdefault(cid, []).append(n)
    linhas: List[str] = []
    for cid in sorted(set(list(por) + list(ultima))):
        itens = sorted(por.get(cid, []), key=lambda n: datetime.strptime(n["data"], "%d/%m/%Y"), reverse=True)
        if not itens:
            if cid in ultima and (agora.date() - ultima[cid].date()).days > 45:
                linhas.append(f"{cid}: o site oficial não publica notícias desde {ultima[cid]:%d/%m/%Y}.")
            continue
        linhas.append(f"\n{cid} (site oficial da Prefeitura):")
        for n in itens[:por_cidade]:
            tit = _normal(n.get("titulo", "")).strip().rstrip(".")
            tit = tit[:1].upper() + tit[1:]
            res = _normal(n.get("resumo", "")).strip()
            if res and not re.search(r"[.!?]\s*$", res.rstrip(".… ")) and (res.endswith("...") or res.endswith("…") or len(res) >= 150):
                corte = max(res.rfind(", ", 0, 230), res.rfind(". ", 0, 230))
                res = (res[:corte] if corte > 60 else res[:200].rsplit(" ", 1)[0]) + "…"
            else:
                res = _primeira_frase(res, 230)
            frase = f"{tit} ({_quando_data(n['data'], agora)})."
            if res and res.lower()[:30] != tit.lower()[:30]:
                frase += f" {res}" if res.endswith("…") else f" {res.rstrip('.')}."
            linhas.append(frase)
    return linhas


def _bloco_imprensa(state: Dict[str, Any], agora: datetime, horas: int, cidade: str = "",
                    termos: Optional[List[str]] = None, maximo: int = 6) -> List[str]:
    """Imprensa regional (NAO oficial): manchete + 1a frase, com fonte e ha quantos dias."""
    import unicodedata

    def _n(x: str) -> str:
        return unicodedata.normalize("NFKD", x or "").encode("ascii", "ignore").decode().lower()
    limite = agora.date() - timedelta(days=max(1, horas // 24))
    itens = []
    vistos = set()
    for n in state.get("imprensa_news", []):
        try:
            dt = datetime.strptime(n.get("data", ""), "%d/%m/%Y")
        except Exception:
            continue
        if dt.date() < limite:
            continue
        blob = _n(f"{n.get('titulo', '')} {n.get('resumo', '')}")
        if cidade and _n(cidade) not in blob and _n(cidade) not in _n(n.get("fonte", "")):
            continue
        if termos and not any(_n(t) in blob for t in termos):
            continue
        chave = _n(n.get("titulo", ""))[:50]
        if chave in vistos:
            continue
        vistos.add(chave)
        itens.append((dt, n))
    itens.sort(key=lambda x: x[0], reverse=True)
    linhas = []
    for dt, n in itens[:maximo]:
        tit = _normal(n.get("titulo", "")).strip().rstrip(".")
        res = _primeira_frase(_normal(n.get("resumo", "")), 200)
        frase = f"{n.get('fonte', 'Imprensa')}, {_quando_data(n['data'], agora)}: {tit}."
        if res and _n(res)[:30] != _n(tit)[:30]:
            frase += f" {res.rstrip('.…')}."
        linhas.append(frase)
    return linhas


def _alvo_pessoa(cfg: Dict[str, Any], chave: str) -> Optional[Dict[str, Any]]:
    try:
        from dossier import _resolve_target
        alvo = _resolve_target(cfg, chave)
        return alvo if alvo.get("tipo") == "politico" else None
    except Exception:
        return None


FILTROS_TITULO = {
    "geral": "",
    "junqueiropolis": "só Junqueirópolis",
    "dracena": "só Dracena",
    "vereadores": "vereadores de Junqueirópolis",
    "regiao": "região da Alta Paulista",
    "imprensa": "imprensa regional",
}


def _resumo_curto(res: str, limite: int = 180) -> str:
    """Resumo que o site entrega cortado ("...de Junqueiropolis,") termina em '…' no ultimo trecho inteiro."""
    res = re.sub(r"\s+", " ", _normal(res or "")).strip()
    if not res:
        return ""
    m = re.search(r"^(.{40,}?[a-z0-9)\]”\"])[.!?](?:\s|$)", res)
    if m and len(m.group(1)) <= limite:
        return m.group(1) + "."
    corte = max(res.rfind(", ", 0, limite), res.rfind("; ", 0, limite))
    base = res[:corte] if corte > 50 else res[:limite].rsplit(" ", 1)[0]
    return base.rstrip(" ,;:-–(") + "…"


def _n_ascii(x: str) -> str:
    import unicodedata
    return unicodedata.normalize("NFKD", x or "").encode("ascii", "ignore").decode().lower()


def _noticias_oficiais(state: Dict[str, Any], agora: datetime, horas: int, incluir: Optional[List[str]] = None,
                       excluir: Optional[List[str]] = None, por_cidade: int = 3) -> List[str]:
    """Noticias dos SITES DAS PREFEITURAS: 'Site da Prefeitura de X:' e depois cada noticia."""
    por: Dict[str, List[Any]] = {}
    for n in state.get("regiao_news", []):
        cid = n.get("cidade", "")
        if (incluir and cid not in incluir) or (excluir and cid in excluir):
            continue
        dt = _na_janela(n, agora, horas)
        if dt:
            por.setdefault(cid, []).append((dt, n))
    linhas: List[str] = []
    for cid in sorted(por):
        linhas.append(f"Site da Prefeitura de {cid}:")
        for dt, n in sorted(por[cid], key=lambda x: x[0], reverse=True)[:por_cidade]:
            tit = _normal(n.get("titulo", "")).strip().rstrip(".!")
            tit = tit[:1].upper() + tit[1:]
            res = _resumo_curto(n.get("resumo", ""), 180)
            frase = f"{_dia_falado(n['data'], agora)}: {tit}."
            if res and _n_ascii(res)[:30] != _n_ascii(tit)[:30]:
                frase += f" {res}"
            linhas.append(frase)
    return linhas


def _imprensa(state: Dict[str, Any], agora: datetime, horas: int, cidade: str = "", excluir: Optional[List[str]] = None,
              termos: Optional[List[str]] = None, maximo: int = 4) -> List[str]:
    """Imprensa: 'Segundo a Folha Regional:' UMA vez e depois todas as noticias dela; depois a proxima fonte."""
    por_fonte: Dict[str, List[Any]] = {}
    vistos = set()
    for n in state.get("imprensa_news", []):
        dt = _na_janela(n, agora, horas)
        if not dt:
            continue
        blob = _n_ascii(f"{n.get('titulo', '')} {n.get('resumo', '')} {n.get('fonte', '')}")
        if cidade and _n_ascii(cidade) not in blob:
            continue
        if excluir and any(_n_ascii(c) in blob for c in excluir):
            continue
        if termos and not any(_n_ascii(t) in blob for t in termos):
            continue
        chave = _n_ascii(n.get("titulo", ""))[:50]
        if chave in vistos:
            continue
        vistos.add(chave)
        por_fonte.setdefault(_fonte_falada(n.get("fonte", "")), []).append((dt, n))
    linhas: List[str] = []
    total = 0
    for fonte, lst in sorted(por_fonte.items(), key=lambda kv: -len(kv[1])):
        if total >= maximo:
            break
        linhas.append(f"Segundo {fonte}:")
        for dt, n in sorted(lst, key=lambda x: x[0], reverse=True)[:max(1, maximo - total)]:
            tit = _normal(n.get("titulo", "")).strip().rstrip(".")
            tit = re.sub(r"^[A-ZÀ-Ú ]{3,20}:\s*", "", tit)  # tira "FLÓRIDA:" do comeco
            res = _resumo_curto(n.get("resumo", ""), 170)
            frase = f"{_dia_falado(n['data'], agora)}: {tit}."
            if res and _n_ascii(res)[:30] != _n_ascii(tit)[:30]:
                frase += f" {res}"
            linhas.append(frase)
            total += 1
    return linhas


def _pedidos_vereadores(state: Dict[str, Any], agora: datetime, horas: int, termos: Optional[List[str]] = None,
                        maximo_por_autor: int = 2) -> List[str]:
    """Indicacoes/requerimentos/mocoes (dados abertos da Camara): quem pediu o que."""
    limite = (agora.replace(tzinfo=None) - timedelta(hours=max(24, horas))).date()
    por: Dict[str, List[Dict[str, Any]]] = {}
    for p in state.get("proposicoes_pedidos", []):
        try:
            if datetime.strptime(p.get("data", ""), "%d/%m/%Y").date() < limite:
                continue
        except Exception:
            continue
        autor = p.get("autor") or "Autor não informado"
        if termos and not any(_n_ascii(t) in _n_ascii(autor) for t in termos):
            continue
        por.setdefault(autor, []).append(p)
    nomes_tipo = {"IND": "indicação", "REQ": "requerimento", "MOC": "moção"}
    linhas = []
    for autor, lst in sorted(por.items(), key=lambda kv: -len(kv[1])):
        qtd = len(lst)
        tipos = sorted({nomes_tipo.get(p["tipo"], p["tipo"]) for p in lst})
        f = f"{autor} fez {qtd} {'pedido' if qtd == 1 else 'pedidos'} ({', '.join(tipos)}): "
        f += "; ".join(_resumo_curto(p["assunto"], 150).rstrip(".…") for p in lst[:maximo_por_autor])
        f += "." if qtd <= maximo_por_autor else f"; e mais {qtd - maximo_por_autor}."
        linhas.append(f)
    return linhas


def _coletar_itens(state: Dict[str, Any], limite: datetime) -> List[Dict[str, Any]]:
    out = []
    for it in state.get("queue", {}).values():
        try:
            criado = datetime.strptime(str(it.get("created_at", ""))[:16], "%d/%m/%Y %H:%M")
        except Exception:
            continue
        if criado >= limite:
            out.append(it)
    out.sort(key=lambda x: (int(x.get("priority", 9)), x.get("created_at", "")))
    return out


def _frases_por_grupo(itens: List[Dict[str, Any]]) -> Dict[str, Any]:
    grupos: Dict[str, List[str]] = {}
    extra = {"prorrog": [], "viagens": [], "licit": 0}
    for it in itens:
        f = _frase_item(it)
        grupos.setdefault(f["grupo"], []).extend(f["frases"])
        extra["prorrog"].extend(f["prorrogacoes"])
        if f["viagem"]:
            extra["viagens"].append(f["viagem"])
        extra["licit"] += 1 if f.get("licitacao") else 0
    return {"grupos": grupos, **extra}


def _brl(v: float) -> str:
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _secao(titulo: str, grupos: Dict[str, List[str]], ordem_prefixos: List[str]) -> List[str]:
    """Uma secao de cidade: subtitulos curtos (Prefeitura, Licitações, Câmara...) e frases objetivas."""
    linhas: List[str] = []
    nomes = sorted(grupos, key=lambda g: next((k for k, p in enumerate(ordem_prefixos) if g.startswith(p)), 99))
    for g in nomes:
        frases = list(dict.fromkeys(x for x in grupos[g] if x.strip(". ")))
        if not frases:
            continue
        if g.startswith("Redes sociais"):
            sub = "Nas redes sociais dos políticos"
        elif g.startswith("Para investigar"):
            sub = "Para investigar, não é acusação"
        elif g.startswith("Outros órgãos"):
            sub = "Outros órgãos públicos (não é a Prefeitura)"
        elif g.startswith("Alertas — Tempo"):
            sub = "Tempo"
        elif g.startswith("Alertas — Saúde"):
            sub = "Saúde, dados do SUS"
        elif g.startswith("Imprensa"):
            sub = "Na imprensa"
        elif g.startswith("Outros órgãos — Governo Federal"):
            sub = "Dinheiro federal"
        elif g.startswith("Alertas"):
            sub = "Alerta oficial"
        else:
            quem = "Câmara" if g.startswith("Câmara") else "Prefeitura"
            sub = f"{quem}, {g.split(' — ')[-1].lower()}" if " — " in g else quem
            sub = sub.replace("gastos (tribunal de contas)", "gastos no Tribunal de Contas").replace("diário oficial", "Diário Oficial")
        linhas.append(f"{sub}:")
        linhas.extend(frases[:6])
    return ([f"\n{titulo}"] + linhas) if linhas else []


def _sem_repeticao(itens: List[Dict[str, Any]], state: Dict[str, Any], agora: datetime, so_novos: bool) -> List[Dict[str, Any]]:
    """Sem cara de exagero: 1 alerta do INMET (o mais recente, com a conta dos outros), 1 previsao por cidade,
    leis/projetos so se forem dos ultimos 3 dias e, nos resumos automaticos, nada que ja foi dito antes."""
    from collectors import describe_event_date
    ditos = set(state.get("boletim_ditos") or []) if so_novos else set()
    alertas = [i for i in itens if str(i.get("id", "")).startswith("ac_")]
    out: List[Dict[str, Any]] = []
    tempo_visto = set()
    def _k(x: Dict[str, Any]) -> str:
        c = str(x.get("created_at", ""))
        return c[6:10] + c[3:5] + c[:2] + c[11:]
    for it in sorted(itens, key=_k, reverse=True):
        iid = str(it.get("id", ""))
        tipo = iid.split("_")[0]
        if iid in ditos:
            continue
        if tipo == "ac":
            if it is not max(alertas, key=lambda x: (str(x.get("created_at", ""))[6:10] + str(x.get("created_at", ""))[3:5]
                                                     + str(x.get("created_at", ""))[:2] + str(x.get("created_at", ""))[11:])):
                continue
            it = dict(it, _outros=len(alertas) - 1)
        if tipo in ("tempo", "chuva6h"):
            cid = _cidade(it)
            if cid in tempo_visto:
                continue
            tempo_visto.add(cid)
        if tipo in ("lei", "prop"):
            info = describe_event_date(str(it.get("data_dado", ""))[:10])
            if not info.get("parsed") or info.get("days_ago", 99) > 3:
                continue
        out.append(it)
    if so_novos:  # tudo o que entrou na conta (inclusive o repetido que ficou de fora) conta como ja dito
        state["boletim_ditos"] = (list(state.get("boletim_ditos") or []) + [i["id"] for i in itens if i.get("id")])[-600:]
    out.sort(key=lambda x: (int(x.get("priority", 9)), x.get("created_at", "")))
    return out


def montar_boletim(state: Dict[str, Any], agora: datetime, horas: int = 24, filtro: str = "geral",
                   cfg: Optional[Dict[str, Any]] = None, ouvinte: str = "Jeff e Maíra", so_novos: bool = False) -> str:
    """Radio objetiva: "Fala, Jeff!" e ja entra no conteudo. Ordem: Junqueiropolis -> Dracena -> regiao.
    filtro: geral | junqueiropolis | dracena | vereadores | regiao | imprensa | <politico>."""
    filtro = _n_ascii((filtro or "geral").strip())
    filtro = {"junq": "junqueiropolis", "região": "regiao"}.get(filtro, filtro)
    alvo = None
    if filtro not in FILTROS_TITULO:
        alvo = _alvo_pessoa(cfg or {}, filtro)
        if not alvo:
            filtro = "geral"
    nome = ouvinte or "pessoal"
    dias = max(1, horas // 24)
    periodo = ("última hora" if horas <= 1 else f"últimas {horas} horas" if horas < 24 else
               "últimas 24 horas" if horas == 24 else f"últimos {dias} dias")
    data_txt = f"{_DIAS[agora.weekday()]}, {agora.day} de {_MESES[agora.month - 1]}"
    limite = agora.replace(tzinfo=None) - timedelta(hours=horas)
    itens = _sem_repeticao(_coletar_itens(state, limite), state, agora, so_novos)

    if alvo:
        pessoa = re.sub(r"\s*\(.*$", "", alvo["profile"].get("nome_destaque", filtro))
        cab = f"Fala, {nome}! Tudo sobre {pessoa}, {periodo}."
    else:
        extra = FILTROS_TITULO[filtro]
        cab = f"Fala, {nome}! {data_txt.capitalize()}, {periodo}" + (f", {extra}" if extra else "") + "."
    partes = [cab]
    ordem = ["Alertas", "Prefeitura de Junqueirópolis — Diário", "Prefeitura de Junqueirópolis — Licitações",
             "Prefeitura de Junqueirópolis — Gastos", "Outros órgãos", "Câmara de Junqueirópolis — Atos",
             "Câmara de Junqueirópolis — Projetos", "Câmara de Junqueirópolis — Viagens",
             "Câmara de Junqueirópolis — Notícias", "Redes sociais", "Para investigar", "Prefeitura de Dracena"]

    if alvo:
        resumo_sem_ranking = lambda it: re.split(r"Ranking parcial|Também aparecem no PDF", str(it.get("resumo", "")))[0]
        termos = [t for t in alvo["search_terms"] if len(t) >= 4]
        meus = [it for it in itens if any(_n_ascii(t) in _n_ascii(f"{it.get('tag_header', '')} {it.get('titulo', '')} "
                                                                      f"{resumo_sem_ranking(it)}") for t in termos)]
        meus += [it for it in itens if str(it.get("id", "")).startswith("prop") and it not in meus and
                 any(_n_ascii(t) in _n_ascii(str(it.get("prop_autor", ""))) for t in termos)]
        g = _frases_por_grupo(meus)
        partes.extend(_secao("", g["grupos"], ordem)[1:] or ["Nada novo nas fontes oficiais sobre essa pessoa no período."])
        ped = _pedidos_vereadores(state, agora, horas, termos=[t for t in alvo["search_terms"] if len(t.split()) >= 2])
        if ped:
            partes += ["Pedidos na Câmara:"] + ped
        try:
            from tce_historico import _all_regs, _cache_range, fmt_brl
            regs = [r for r in _all_regs(state, "pessoas", alvo["profile"].get("nome_destaque", "")) if r["vl"] > 0]
            if regs:
                partes.append(f"No Tribunal de Contas, de {_cache_range(state).split(';')[0]}: {len(regs)} pagamentos no nome dele, "
                              f"total {fmt_brl(sum(r['vl'] for r in regs))}; o último, {fmt_brl(regs[0]['vl'])} em {regs[0]['dt']}. "
                              "O Tribunal não informa o motivo.")
        except Exception as e:
            print(f"[boletim] TCE pessoa: {e}")
        partes.extend(_imprensa(state, agora, horas, termos=[t for t in alvo["search_terms"] if len(t.split()) >= 2]))
    else:
        g = _frases_por_grupo(itens)
        gr = g["grupos"]
        g_junq = {k: v for k, v in gr.items() if "Dracena" not in k}
        g_drac = {k: v for k, v in gr.items() if "Dracena" in k}
        if filtro == "vereadores":
            g_junq = {k: v for k, v in g_junq.items() if k.startswith("Câmara")}
        mostrar_junq = filtro in ("geral", "junqueiropolis", "vereadores")
        mostrar_drac = filtro in ("geral", "dracena")
        mostrar_reg = filtro in ("geral", "regiao", "imprensa")
        if mostrar_junq:
            sec = _secao("JUNQUEIRÓPOLIS", g_junq, ordem)
            ped = _pedidos_vereadores(state, agora, horas)
            if ped:
                sec = (sec or ["\nJUNQUEIRÓPOLIS"]) + ["Câmara, pedidos dos vereadores:"] + ped[:6 if filtro == "vereadores" else 3]
            if filtro != "vereadores":
                ofi = _noticias_oficiais(state, agora, horas, incluir=["Junqueirópolis"])
                imp = _imprensa(state, agora, horas, cidade="Junqueirópolis")
                if ofi:
                    sec = (sec or ["\nJUNQUEIRÓPOLIS"]) + ofi
                if imp:
                    sec = (sec or ["\nJUNQUEIRÓPOLIS"]) + imp
            partes.extend(sec or ["\nJUNQUEIRÓPOLIS", "Nada novo no período."])
        if mostrar_drac:
            sec = _secao("DRACENA", g_drac, ordem)
            ofi = _noticias_oficiais(state, agora, horas, incluir=["Dracena"])
            imp = _imprensa(state, agora, horas, cidade="Dracena")
            if ofi:
                sec = (sec or ["\nDRACENA"]) + ofi
            if imp:
                sec = (sec or ["\nDRACENA"]) + imp
            partes.extend(sec or ["\nDRACENA", "Nada novo no período."])
        if mostrar_reg:
            sec: List[str] = []
            if filtro != "imprensa":
                ofi = _noticias_oficiais(state, agora, horas, excluir=["Junqueirópolis", "Dracena"])
                if ofi:
                    sec += ofi
                parados = []
                for n in state.get("regiao_news", []):
                    pass
            imp = _imprensa(state, agora, horas, excluir=["Junqueirópolis", "Dracena"] if filtro != "imprensa" else None,
                            maximo=10 if filtro in ("imprensa", "regiao") else 4)
            if imp:
                sec += imp
            partes.extend(["\nREGIÃO"] + (sec or ["Nada novo no período."]))
        comum = []
        if len(g["prorrog"]) >= 2 and filtro in ("geral", "junqueiropolis", "dracena"):
            total = sum(float(v.replace("R$", "").replace(".", "").replace(",", ".")) for v, _ in g["prorrog"])
            comum.append(f"{len(g['prorrog'])} contratos prorrogados, somando {_brl(total)}")
        if len(g["viagens"]) >= 2 and filtro in ("geral", "junqueiropolis", "vereadores"):
            total = sum(float(v.replace("R$", "").replace(".", "").replace(",", ".")) for v in g["viagens"])
            comum.append(f"{len(g['viagens'])} viagens de vereadores, custo total {_brl(total)}")
        if g["licit"] >= 2 and filtro in ("geral", "junqueiropolis"):
            comum.append(f"{g['licit']} licitações abertas")
        if comum:
            partes.append(f"\nResumindo, {nome.split(' e ')[0] if ' e ' not in nome else nome}: " + "; ".join(comum) + ".")
    pend = sum(1 for it in state.get("queue", {}).values()
               if it.get("status") in ("AGUARDANDO APROVAÇÃO", "AGUARDANDO EDIÇÃO"))
    partes.append(f"\nAté mais, {nome}!")
    texto = "\n".join(partes)
    texto = re.sub(r"…\.", "…", texto)
    texto = re.sub(r"\.\.+", ".", texto)
    return texto
