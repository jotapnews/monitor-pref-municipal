import csv
import hashlib
import html
import io
import json
import re
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from tcesp import summarize_prefeitura_gastos

TZ_SP = timezone(timedelta(hours=-3))
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 MonitoramentoJP/2.0"}

STOPWORDS = {
    "de", "da", "do", "das", "dos", "a", "o", "as", "os", "e", "em", "na", "no",
    "nas", "nos", "para", "por", "com", "sem", "que", "um", "uma", "ao", "aos",
    "se", "suas", "seus", "sua", "seu", "sobre", "entre", "apos", "ate",
}


def now_sp() -> datetime:
    return datetime.now(TZ_SP)


def fmt_dt(dt: Optional[datetime] = None) -> str:
    return (dt or now_sp()).strftime("%d/%m/%Y %H:%M")


WEEKDAYS_PT = [
    "segunda-feira",
    "terça-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sábado",
    "domingo",
]
MONTHS_PT = {
    "jan": 1, "fev": 2, "mar": 3, "abr": 4, "mai": 5, "jun": 6,
    "jul": 7, "ago": 8, "set": 9, "out": 10, "nov": 11, "dez": 12,
}


def parse_pt_date(date_str: str) -> Optional[datetime]:
    s = (date_str or "").strip()
    if not s:
        return None
    m = re.search(r"(\d{2})/(\d{2})/(\d{4})", s)
    if m:
        try:
            return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), tzinfo=TZ_SP)
        except ValueError:
            return None
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=TZ_SP)
        except ValueError:
            return None
    m = re.search(r"(\d{2})\s+([A-Za-z]{3})\s+(\d{4})", s)
    if m:
        mon = MONTHS_PT.get(m.group(2).lower())
        if mon:
            try:
                return datetime(int(m.group(3)), mon, int(m.group(1)), tzinfo=TZ_SP)
            except ValueError:
                return None
    return None


def describe_event_date(date_str: str) -> Dict[str, Any]:
    """Retorna dia da semana, se foi final de semana, quantos dias atrás aconteceu e frase pronta."""
    dt = parse_pt_date(date_str)
    if not dt:
        return {"parsed": False, "is_weekend": False, "summary": date_str or "", "ago": ""}
    hoje = now_sp().date()
    delta = (hoje - dt.date()).days
    wd_idx = dt.weekday()
    wd_name = WEEKDAYS_PT[wd_idx]
    is_weekend = wd_idx in (5, 6)
    d_fmt = dt.strftime("%d/%m/%Y")

    if delta == 0:
        ago = "hoje"
    elif delta == 1:
        ago = "ontem (há 1 dia)"
    elif delta > 1:
        ago = f"há {delta} dias"
    elif delta == -1:
        ago = "amanhã"
    else:
        ago = f"daqui a {abs(delta)} dias"

    art = "num" if wd_idx in (5, 6) else "numa"
    summary = f"{d_fmt} ({wd_name}, {ago})"
    weekend_tag = f"⚠️ FINAL DE SEMANA ({art} {wd_name}, dia {d_fmt} — {ago})" if is_weekend else ""
    return {
        "parsed": True,
        "date_fmt": d_fmt,
        "weekday": wd_name,
        "is_weekend": is_weekend,
        "days_ago": delta,
        "ago": ago,
        "summary": summary,
        "weekend_tag": weekend_tag,
        "art": art,
    }


def make_id(prefix: str, key: str) -> str:
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]
    return f"{prefix}_{digest}"


def norm_text(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text.lower()).strip()


def content_signature(text: str) -> str:
    """Assinatura normalizada para evitar duplicação entre Instagram/Facebook/Portais."""
    cleaned = re.sub(r"https?://\S+", " ", text or "")
    cleaned = re.sub(r"[^a-zA-Z0-9À-ÿ\s]", " ", cleaned)
    tokens = [w for w in norm_text(cleaned).split() if len(w) >= 3 and w not in STOPWORDS]
    core = " ".join(tokens[:14])
    return hashlib.sha1(core.encode("utf-8")).hexdigest()[:12]


def clean_html(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw or "")
    txt = html.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip()


def fetch_text(url: str, timeout: int = 18) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="ignore")


def fetch_json(url: str, timeout: int = 18) -> Any:
    return json.loads(fetch_text(url, timeout=timeout))


def abs_url(base: str, href: str) -> str:
    return urllib.parse.urljoin(base, href)


def in_cooldown(state: Dict[str, Any], key: str, hours: float) -> bool:
    last_iso = state.get("cooldowns", {}).get(key)
    if not last_iso:
        return False
    try:
        last_dt = datetime.fromisoformat(last_iso)
        return (now_sp() - last_dt) < timedelta(hours=hours)
    except Exception:
        return False


def set_cooldown(state: Dict[str, Any], key: str) -> None:
    state.setdefault("cooldowns", {})[key] = now_sp().isoformat()


def parse_brl(value_str: str) -> float:
    m = re.search(r"([\d\.]+,\d{2})", value_str or "")
    if not m:
        return 0.0
    try:
        return float(m.group(1).replace(".", "").replace(",", "."))
    except Exception:
        return 0.0


def fmt_brl(val: float) -> str:
    s = f"{val:,.2f}"
    return "R$ " + s.replace(",", "X").replace(".", ",").replace("X", ".")


def detect_destaque_junqueiropolis(cfg: Dict[str, Any], text: str) -> Tuple[str, List[str]]:
    """
    Identifica se há Prefeito, Vice, Ex-Prefeito ou Vereador(es) de Junqueirópolis
    citados no texto, retornando (categoria_destaque, lista_de_nomes_em_destaque).
    """
    nt = norm_text(text)
    pol = cfg.get("politicos_junqueiropolis", {})

    vereadores_found: List[str] = []
    for v in pol.get("vereadores", []):
        for alias in v.get("aliases", []):
            a = norm_text(alias)
            if a and re.search(rf"\b{re.escape(a)}\b", nt):
                if v["nome_destaque"] not in vereadores_found:
                    vereadores_found.append(v["nome_destaque"])
                break

    exec_found: List[Tuple[str, str]] = []
    for e in pol.get("executivo", []):
        for alias in e.get("aliases", []):
            a = norm_text(alias)
            if a and re.search(rf"\b{re.escape(a)}\b", nt):
                pair = (e["cargo"], e["nome_destaque"])
                if pair not in exec_found:
                    exec_found.append(pair)
                break

    if vereadores_found:
        return ("VEREADOR", vereadores_found)
    if exec_found:
        return (exec_found[0][0], [p[1] for p in exec_found])
    return ("", [])


def simplificar_juridiques(texto: str) -> str:
    """Traduz termos jurídicos difíceis de leis/atos municipais para linguagem simples (100% grátis, sem IA paga)."""
    nt = norm_text(texto)
    explicacoes: List[str] = []

    regras = [
        ("abona", "Abono de falta (o vereador não tem desconto no salário pela ausência)."),
        ("deslocamento institucional", "Autorização oficial de viagem a trabalho representando o município/Câmara."),
        ("credito adicional suplementar", "Autoriza acrescentar dinheiro extra no orçamento para uma despesa já prevista."),
        ("credito adicional especial", "Autoriza criar uma nova despesa no orçamento que não estava prevista antes."),
        ("inexigibilidade", "Contratação direta sem licitação, justificada por fornecedor único ou lei específica."),
        ("dispensa de licitacao", "Contratação direta sem licitação dentro das hipóteses permitidas por lei."),
        ("termo aditivo", "Prorrogação de prazo ou ajuste de valor em um contrato já existente."),
        ("termo de colaboracao", "Repasse de verba pública para parceria com entidade/instituição."),
        ("termo de fomento", "Repasse de verba pública para apoiar projeto de entidade/instituição."),
        ("pregao eletronico", "Compra pública por disputa de menor preço pela internet."),
        ("chamamento publico", "Seleção pública para entidades ou projetos receberem recursos."),
        ("utilizacao do veiculo", "Regra sobre uso de carro oficial da Câmara/Prefeitura."),
        ("transferida a realizacao", "Mudança de data ou horário de sessão oficial."),
        ("estrutura organizacional", "Mudança na organização de cargos, setores ou funcionamento interno."),
        ("revoga", "Cancela ou retira de vigor uma norma anterior."),
        ("altera a redacao", "Muda regras ou trechos de uma lei que já existia."),
        ("institui", "Cria oficialmente uma nova regra, programa ou comissão."),
        ("suplementacao", "Reforço de verba no orçamento municipal."),
        ("contas", "Análise ou aprovação da prestação de contas de dinheiro público."),
        ("mesa diretora", "Escolha ou decisão dos vereadores que comandam a Câmara (presidente, vice e secretários)."),
    ]
    for chave, explicacao in regras:
        if chave in nt and explicacao not in explicacoes:
            explicacoes.append(explicacao)

    if explicacoes:
        return " ".join(explicacoes[:2])
    return "Ato oficial publicado — consulte o resumo e o link oficial abaixo para os detalhes completos."


# ---------------------------------------------------------------------------
# ETIQUETA 3: ALERTA CIVIL (PRIORIDADE 1 — TOPO DA FILA)
# ---------------------------------------------------------------------------
def collect_alerta_civil(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    ibge_map = {
        c["ibge"]: c["nome"]
        for c in cfg.get("cidades", {}).values()
        if c.get("ibge")
    }
    try:
        data = fetch_json("https://apiprevmet3.inmet.gov.br/avisos/ativos", timeout=20)
    except Exception as e:
        print(f"[alerta_civil] Erro INMET: {e}")
        return items

    for bucket in ("hoje", "futuro"):
        for aviso in data.get(bucket, []) or []:
            geocodes = str(aviso.get("geocodes", ""))
            matched_cities = [nome for code, nome in ibge_map.items() if code in geocodes]
            if not matched_cities:
                continue
            aviso_id = str(aviso.get("id_aviso") or aviso.get("id") or aviso.get("codigo") or "")
            seq = str(aviso.get("id_sequencia") or "1")
            item_id = make_id("ac", f"inmet:{aviso_id}:{seq}")
            if item_id in state["seen_ids"]:
                continue

            desc = str(aviso.get("descricao") or "Alerta meteorológico").strip()
            sev = str(aviso.get("severidade") or "").strip()
            cor = str(aviso.get("aviso_cor") or "").strip()
            inicio = str(aviso.get("inicio") or aviso.get("data_inicio") or fmt_dt()).strip()
            fim = str(aviso.get("fim") or aviso.get("data_fim") or "").strip()
            riscos = aviso.get("riscos") or []
            instrucoes = aviso.get("instrucoes") or []
            riscos_txt = "; ".join(str(x).strip() for x in riscos[:2] if x) if isinstance(riscos, list) else str(riscos).strip()
            inst_txt = "; ".join(str(x).strip() for x in instrucoes[:2] if x) if isinstance(instrucoes, list) else str(instrucoes).strip()

            cidades_str = " e ".join(matched_cities)
            resumo_lines = [
                f"{desc} ({sev or cor}) para {cidades_str}.",
                f"Vigência oficial: {inicio}" + (f" até {fim}" if fim else ""),
            ]
            if riscos_txt:
                resumo_lines.append(f"Riscos: {riscos_txt}")
            if inst_txt:
                resumo_lines.append(f"Orientação Defesa Civil/INMET: {inst_txt}")

            items.append({
                "id": item_id,
                "priority": 1,
                "etiqueta": f"ALERTA CIVIL — {cidades_str.upper()}",
                "tag_header": f"🚨🚨 [ALERTA CIVIL — TOPO DA FILA] ({cidades_str.upper()})",
                "titulo": f"{desc} ({cidades_str})",
                "resumo": "\n".join(resumo_lines),
                "fonte": "INMET / Defesa Civil (Alerta Oficial)",
                "link": f"https://alertas2.inmet.gov.br/{aviso_id}" if aviso_id else "https://alertas2.inmet.gov.br/",
                "data_dado": inicio,
                "aviso": "Alerta oficial de órgão competente. Sempre verificar atualização antes de publicar.",
            })
    return items


# ---------------------------------------------------------------------------
# ETIQUETA 1: DIÁRIO OFICIAL (Dracena e Junqueirópolis, com RESUMO DO PDF)
# ---------------------------------------------------------------------------
ACT_HEADER_RE = re.compile(
    r"^(?:DECRETO|PORTARIA|LEI(?:\s+MUNICIPAL|\s+COMPLEMENTAR)?|EDITAL(?:\s+DE\s+[\w\sÀ-ÿ]+)?|"
    r"PREG[ÃA]O(?:\s+ELETR[ÔO]NICO|\s+PRESENCIAL)?|DISPENSA|INEXIGIBILIDADE|CHAMAMENTO\s+P[ÚU]BLICO|"
    r"EXTRATO\s+DO?\s+[\w\sÀ-ÿ]+|TERMO\s+DE\s+[\w\sÀ-ÿ]+|AVISO\s+DE\s+[\w\sÀ-ÿ]+|"
    r"CONCORR[ÊE]NCIA|CONCURSO\s+P[ÚU]BLICO|PROCESSO\s+SELETIVO|CONVOCA[ÇC][ÃA]O|ATO\s+N[º°\.])",
    re.I,
)

_ATO_RE = re.compile(
    r"((?:EXTRATO\s+D[OAE]S?\s+)?(?:TERMO\s+ADITIVO|CONTRATO|PORTARIA|DECRETO|LEI|RESOLU[ÇC][ÃA]O|"
    r"ATA\s+DE\s+REGISTRO\s+DE\s+PRE[ÇC]OS|AVISO\s+DE\s+[A-ZÇÃÉ]+|HOMOLOGA[ÇC][ÃA]O|ADJUDICA[ÇC][ÃA]O|"
    r"DISPENSA|INEXIGIBILIDADE|CONV[ÊE]NIO|EDITAL)[^\n]{0,6}?N[º°ºo\.]*\s*[\d\.]+/\d{2,4})",
    re.I,
)


_ULTIMOS_VALORES_DIARIO: Dict[str, List[Dict[str, str]]] = {}
_ULTIMO_PDF_DIARIO: Dict[str, str] = {}


def _diario_valores(texto: str, max_itens: int = 6) -> List[Dict[str, str]]:
    """Para cada valor em R$ do Diario: empresa, para que (objeto) e ato oficial. So valores com contexto."""
    flat = re.sub(r"\s+", " ", texto)
    achados: List[Dict[str, Any]] = []
    vistos = set()
    for mv in re.finditer(r"R\$\s*([\d\.]+,\d{2})", flat):
        antes = flat[max(0, mv.start() - 1200):mv.start()]
        if re.search(r"Item\s*\d+\s*[–-][^R]{0,160}Valor:\s*$", antes[-220:], re.I):
            continue  # item de tabela (preco unitario): ignora
        objeto_m = list(re.finditer(r"Objeto\s*:\s*(.+?)(?=,?\s*(?:totalizando|no valor|pelo valor|valor (?:global|total)|R\$)|$)", antes, re.I))
        empresa_m = list(re.finditer(r"(?:Contratad[ao]|Detentora|Favorecid[ao]|Empresa)\s*:\s*(.+?)(?:\s+[–-]\s+([^.]+?/[A-Z]{2}))?\s*\.", antes, re.I))
        if not objeto_m and not empresa_m:
            continue
        valor = "R$ " + mv.group(1)
        objeto = objeto_m[-1].group(1).strip(" .,;") if objeto_m else ""
        pr = re.search(r"prorrogad[oa] o prazo de vig[êe]ncia d[oa] (contrato|ata)\s*n[º°o]?\s*([\d/\.]+).*?at[ée] (?:o dia )?(\d{1,2} de [a-zç]+ de \d{4})", objeto, re.I)
        if pr:
            para = f"prorrogar o {pr.group(1).lower()} nº {pr.group(2)} até {pr.group(3)}"
            if re.search(r"suprimid", objeto, re.I):
                para = "reduzir quantidades e " + para
            elif re.search(r"acrescid", objeto, re.I):
                para = "aumentar quantidades e " + para
        else:
            para = objeto[:170]
            para = para[:1].lower() + para[1:] if para else "não informado no texto do Diário"
        empresa = ""
        if empresa_m:
            empresa = empresa_m[-1].group(1).strip(" .,;")
            if empresa_m[-1].group(2):
                empresa += f" ({empresa_m[-1].group(2).strip()})"
        corte = objeto_m[-1].start() if objeto_m else len(antes)
        if empresa_m:
            corte = min(corte, empresa_m[-1].start())
        atos = _ATO_RE.findall(antes[:corte]) or _ATO_RE.findall(antes)  # o ato publicado vem antes do objeto
        ato = re.sub(r"\s+", " ", atos[-1]).strip().title() if atos else ""
        chave = (valor, empresa[:30], para[:40])
        if chave in vistos:
            continue
        vistos.add(chave)
        achados.append({"valor": valor, "valor_num": parse_brl(valor), "para": para, "empresa": empresa[:90], "ato": ato[:70],
                        "objeto": re.sub(r"\s+", " ", objeto)[:300]})
    achados.sort(key=lambda x: x["valor_num"], reverse=True)
    return achados[:max_itens]


def _summarize_diario_pdf(download_url: str, cfg: Dict[str, Any], max_acts: int = 5) -> str:
    if not download_url:
        return ""
    try:
        import pypdf  # type: ignore
    except ImportError:
        return ""

    try:
        dl_html = fetch_text(download_url, timeout=18)
        m = re.search(r'url=([^"\'>\s]+\.pdf)', dl_html, re.I)
        pdf_url = abs_url(download_url, m.group(1)) if m else download_url
        _ULTIMO_PDF_DIARIO[download_url] = pdf_url  # endereco fixo do PDF (o /download/ muda a cada acesso)
        req = urllib.request.Request(pdf_url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=30) as r:
            pdf_bytes = r.read(15 * 1024 * 1024)
        reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    except Exception as e:
        print(f"[diario_pdf] Não foi possível ler PDF ({download_url}): {e}")
        return ""

    num_pages = len(reader.pages)
    acts: List[str] = []
    seen_acts = set()
    valores: List[str] = []
    seen_vals = set()
    full_sample = ""

    for page in reader.pages[:15]:
        raw = page.extract_text() or ""
        full_sample += " " + raw
        lines = [re.sub(r"\s+", " ", ln).strip() for ln in raw.splitlines()]
        lines = [ln for ln in lines if ln and not re.match(r"^Diário Oficial do Município|^https?://", ln, re.I)]

        for idx, ln in enumerate(lines):
            for vm in re.findall(r"R\$\s*[\d\.]+,\d{2}", ln):
                if vm not in seen_vals:
                    seen_vals.add(vm)
                    valores.append(vm)

            if len(acts) >= max_acts:
                continue
            if ACT_HEADER_RE.match(ln) and len(ln) >= 10:
                snippet = ln[:130]
                if idx + 1 < len(lines):
                    nxt = lines[idx + 1]
                    if len(nxt) >= 10 and not ACT_HEADER_RE.match(nxt) and not nxt.lower().startswith("página"):
                        snippet = f"{snippet} — {nxt[:90]}"
                key = norm_text(snippet[:55])
                if key not in seen_acts:
                    seen_acts.add(key)
                    acts.append(f"• {snippet}")

    parts = [f"Resumo automático do PDF ({num_pages} páginas — não precisa abrir para entender):"]
    if acts:
        parts.extend(acts)
    else:
        first_txt = re.sub(r"\s+", " ", (reader.pages[0].extract_text() or "")).strip()
        if first_txt:
            parts.append(f"• Trecho inicial: {first_txt[:260]}...")
    detalhados = _diario_valores(full_sample)
    _ULTIMOS_VALORES_DIARIO[download_url] = detalhados
    if detalhados:
        parts.append("💰 PARA ONDE VAI O DINHEIRO NESTA EDIÇÃO (do maior para o menor):")
        for d in detalhados:
            parts.append(f"• {d['valor']} — para: {d['para']}")
            extra = " | ".join(x for x in (f"🏢 {d['empresa']}" if d["empresa"] else "", f"📄 {d['ato']}" if d["ato"] else "") if x)
            if extra:
                parts.append(f"   {extra}")
        if len(valores) > len(detalhados):
            parts.append(f"   (+ {len(valores) - len(detalhados)} valor(es) de itens/tabelas — ver PDF)")
    elif valores:
        parts.append("💰 Valores citados (o texto não diz claramente para quê — ver PDF): " + ", ".join(valores[:4]))
    _, nomes = detect_destaque_junqueiropolis(cfg, full_sample[:12000])
    if nomes:
        parts.append("👤 Nomes citados no PDF: " + ", ".join(nomes[:4]))
    parts.append("📌 Em linguagem simples: " + simplificar_juridiques(full_sample[:6000]))
    return _mascarar_docs("\n".join(parts))


def collect_diario_oficial(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for cid_key, cidade in cfg.get("cidades", {}).items():
        url = cidade.get("diario_oficial_url")
        if not url:
            continue
        badge = cidade.get("badge", f"[{cidade['sigla']}]")
        try:
            page = fetch_text(url, timeout=20)
        except Exception as e:
            print(f"[diario_oficial:{cid_key}] Erro: {e}")
            continue

        dl_by_ver: Dict[str, str] = {}
        for m in re.finditer(
            r'href=["\']([^"\']*/portal/diario-oficial/ver/(\d+)[^"\']*)["\'](.{0,1500}?)href=["\']([^"\']*/portal/download/diario-oficial/[^"\']+)["\']',
            page,
            re.S | re.I,
        ):
            ver_id = m.group(2)
            if ver_id not in dl_by_ver:
                dl_by_ver[ver_id] = abs_url(url, m.group(4))

        matches = re.findall(
            r'<a[^>]+href=["\']([^"\']*/portal/diario-oficial/ver/(\d+)[^"\']*)["\'][^>]*>(.*?)</a>',
            page,
            re.S | re.I,
        )
        seen_hrefs = set()
        found_for_city = 0
        for href, ver_id, raw_inner in matches:
            full_link = abs_url(url, href)
            if full_link in seen_hrefs:
                continue
            text = clean_html(raw_inner)
            if text.lower() == "ler online":
                continue
            seen_hrefs.add(full_link)
            dl_url = dl_by_ver.get(ver_id, "")
            item_id = make_id("do", f"{cid_key}:{full_link}")
            if item_id in state["seen_ids"]:
                found_for_city += 1
                if found_for_city >= 2:
                    break
                continue

            date_m = re.search(r"(\d{2}/\d{2}/\d{4}(?:\s+às\s+\d{2}h\d{2})?)", text)
            data_dado = date_m.group(1) if date_m else fmt_dt()
            ed_m = re.search(r"(Edição[^L]*?)(?:Ler online|Baixar|Postagem|$)", text, re.I)
            titulo = (ed_m.group(1).strip() if ed_m else text[:120]).strip(" -|")

            pdf_summary = _summarize_diario_pdf(dl_url, cfg)
            if not pdf_summary:  # nao manda card vazio: tenta ler o PDF de novo nas proximas varreduras
                tent = state.setdefault("diario_tentativas", {})
                tent[item_id] = tent.get(item_id, 0) + 1
                if tent[item_id] < 6:
                    print(f"[diario] PDF de {cidade['nome']} nao leu agora (tentativa {tent[item_id]}); tento de novo")
                    continue
            resumo = pdf_summary if pdf_summary else f"Nova edição publicada no Diário Oficial Eletrônico de {cidade['nome']}."

            items.append({
                "id": item_id,
                "priority": 2,
                "etiqueta": f"DIÁRIO OFICIAL — {cidade['sigla']}",
                "tag_header": f"{badge} 📄 DIÁRIO OFICIAL",
                "titulo": f"{titulo} — {cidade['nome']}",
                "resumo": resumo,
                "fonte": f"Diário Oficial de {cidade['nome']} (Site Oficial)",
                "link": full_link,
                "pdf": _ULTIMO_PDF_DIARIO.get(dl_url, dl_url),  # PDF oficial da edicao (endereco fixo)
                "valor_fmt": (_ULTIMOS_VALORES_DIARIO.get(dl_url) or [{}])[0].get("valor", ""),
                "valor_para": (lambda d: (d[0]["para"] + (f" — {d[0]['empresa']}" if d[0].get("empresa") else "")) if d else "")(
                    _ULTIMOS_VALORES_DIARIO.get(dl_url) or []),
                "data_dado": data_dado,
                "aviso": "",
            })
            found_for_city += 1
            if found_for_city >= 2:
                break
    return items


# ---------------------------------------------------------------------------
# LEIS E ATOS DA CÂMARA DE JUNQUEIRÓPOLIS (categorias 69 e 74) — RESUMO SIMPLES
# ---------------------------------------------------------------------------
_MESES = {"janeiro": 1, "fevereiro": 2, "marco": 3, "março": 3, "abril": 4, "maio": 5, "junho": 6, "julho": 7,
          "agosto": 8, "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12}


def _periodo_em_dias(texto: str) -> str:
    """'no periodo de 30 de novembro a 1º de dezembro de 2026' -> '30/11/2026 → 01/12/2026 = 2 dias'."""
    m = re.search(r"per[ií]odo de (\d{1,2})[º°o]?\s*(?:de ([a-zç]+))?\s*(?:de (\d{4}))?\s*a\s*(\d{1,2})[º°o]?\s*de ([a-zç]+)\s*de (\d{4})",
                  texto, re.I)
    if not m:
        return ""
    try:
        ano2, mes2 = int(m.group(6)), _MESES[m.group(5).lower()]
        mes1 = _MESES[m.group(2).lower()] if m.group(2) else mes2
        ano1 = int(m.group(3)) if m.group(3) else (ano2 if mes1 <= mes2 else ano2 - 1)
        d1 = datetime(ano1, mes1, int(m.group(1)))
        d2 = datetime(ano2, mes2, int(m.group(4)))
    except Exception:
        return ""
    dur = (d2.date() - d1.date()).days + 1
    fds = [d for d in (d1 + timedelta(days=i) for i in range(dur)) if d.weekday() >= 5]
    txt = f"{d1:%d/%m/%Y} → {d2:%d/%m/%Y} = {dur} dia{'s' if dur != 1 else ''}"
    if fds:
        txt += f" | ⚠️ FINAL DE SEMANA ({', '.join(d.strftime('%d/%m') for d in fds)})"
    return txt


def _valores_com_contexto(texto: str, max_itens: int = 4) -> List[str]:
    """Cada valor em R$ com a frase oficial onde aparece (para que e)."""
    flat = re.sub(r"\s+", " ", texto)
    out: List[str] = []
    vistos = set()
    for mv in re.finditer(r"R\$\s*[\d\.]+,\d{2}", flat):
        if mv.group(0) in vistos:
            continue
        vistos.add(mv.group(0))
        ini = max(flat.rfind(". ", 0, mv.start()), flat.rfind("; ", 0, mv.start()), mv.start() - 220)
        frase = flat[ini + 1:mv.start()].strip(" .;:,")
        frase = re.sub(r"(?i)^(art\.?\s*\d+[º°o]?\s*[-–]?\s*)", "", frase)
        out.append(f"{mv.group(0)} — para: {frase[-170:] if frase else 'ver texto oficial'}")
        if len(out) >= max_itens:
            break
    return out


def _mascarar_docs(texto: str) -> str:
    """Nao repete CPF/RG de pessoas no Telegram."""
    texto = re.sub(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b", "***.***.***-**", texto)
    texto = re.sub(r"(RG\s*(?:n[º°o]\.?)?\s*)[\d\.\-xX]{5,}", r"\1***", texto)
    return texto


def _resolver_pdf_lei(download_url: str) -> str:
    """Links /portal/download/legislacao/XXX mudam a cada acesso; o PDF final (/publicos/...pdf) e fixo."""
    try:
        h = fetch_text(download_url, timeout=15)
        m = re.search(r'url=([^"\'>\s]+)', h, re.I)
        if m:
            return abs_url(download_url, m.group(1))
    except Exception as e:
        print(f"[leis_junq] nao resolvi PDF {download_url}: {e}")
    return ""


def _ler_pdf_texto(pdf_url: str, max_paginas: int = 6) -> str:
    try:
        import pypdf  # type: ignore
        req = urllib.request.Request(pdf_url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=25) as r:
            data = r.read(10 * 1024 * 1024)
        reader = pypdf.PdfReader(io.BytesIO(data))
        return " ".join((pg.extract_text() or "") for pg in reader.pages[:max_paginas])
    except Exception as e:
        print(f"[leis_junq] nao li PDF {pdf_url}: {e}")
        return ""


def collect_leis_junqueiropolis(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    cidade = cfg.get("cidades", {}).get("junqueiropolis", {})
    badge = cidade.get("badge", "🟢 [JUNQUEIRÓPOLIS]")
    leis_urls = cidade.get("leis_decretos_urls", [])

    for entry in leis_urls:
        url = entry.get("url", "")
        cat_nome = entry.get("nome", "Leis / Atos da Câmara")
        if not url:
            continue
        try:
            page = fetch_text(url, timeout=20)
        except Exception as e:
            print(f"[leis_junq] Erro {url}: {e}")
            continue

        matches = re.findall(
            r'<a[^>]+href=["\'](/portal/download/legislacao/[^"\']+)["\'][^>]*>(.*?)</a>',
            page,
            re.S | re.I,
        )
        added = 0
        for href, raw_inner in matches:
            full_link = abs_url(url, href)
            txt = clean_html(raw_inner)
            if len(txt) < 20:
                continue
            date_m = re.search(r"Data:\s*(\d{2}/\d{2}/\d{4})", txt)
            data_dado = date_m.group(1) if date_m else fmt_dt()
            # ID pelo CONTEUDO (data + texto): o link de download muda a cada acesso
            item_id = make_id("lei", f"junq:{data_dado}:{norm_text(txt)[:240]}")
            ja_enviada = item_id in state["seen_ids"] or any(
                q.get("id", "").startswith("lei") and txt[:200] in q.get("resumo", "")
                for q in state.get("queue", {}).values()
            )
            if ja_enviada:
                if item_id not in state["seen_ids"]:
                    state["seen_ids"].append(item_id)
                added += 1
                if added >= 2:
                    break
                continue

            sit_m = re.search(r"Situação:\s*([^A-Z]*?[A-Za-zÀ-ÿ\s]+?)(?=Autoria:|$)", txt)
            situacao = sit_m.group(1).strip() if sit_m else "Oficial"
            aut_m = re.search(
                r"Autoria:\s*(Mesa Diretora\s*\([^)]*\)|Presid[êe]ncia|Prefeito(?: Municipal)?|Poder Executivo|"
                r"Vereador[a]?\s+[A-ZÀ-Ú][\wÀ-ú]+(?:\s+[A-ZÀ-Ú][\wÀ-ú]+){0,3}|Comiss[ãa]o[^.]{0,60}?(?=\s+[A-ZÀ-Ú][a-zà-ú]))",
                txt)
            autoria = aut_m.group(1).strip() if aut_m else ""
            ementa = txt[aut_m.end():].strip() if aut_m else re.sub(r"^.*?Situação:\s*\S+(?:\s+vigor)?\s*", "", txt)
            ementa = _mascarar_docs(ementa)

            pdf_url = _resolver_pdf_lei(full_link)
            nome_ato = ""
            if pdf_url:
                arq = urllib.parse.unquote(pdf_url.rsplit("/", 1)[-1])
                nm = re.match(r"([a-z_]+?)_n(\d+)", arq, re.I)
                if nm:
                    nome_ato = f"{nm.group(1).replace('_', ' ').title()} nº {nm.group(2)}/{data_dado[-4:]}"
            pdf_txt = _ler_pdf_texto(pdf_url) if pdf_url else ""
            if pdf_txt:  # o nome oficial no topo do PDF vale mais que o nome do arquivo
                m_ato = re.search(
                    r"(ATO DA (?:MESA(?: DIRETORA)?|PRESID[ÊE]NCIA)|PORTARIA|DECRETO(?: LEGISLATIVO)?|LEI(?: COMPLEMENTAR)?|"
                    r"RESOLU[ÇC][ÃA]O|REQUERIMENTO|INDICA[ÇC][ÃA]O|MO[ÇC][ÃA]O)\s*N[º°o\.]*\s*(\d+)\s*/\s*(\d{4})",
                    re.sub(r"\s+", " ", pdf_txt[:1200]), re.I)
                if m_ato:
                    nome_ato = f"{m_ato.group(1).title()} nº {m_ato.group(2)}/{m_ato.group(3)}"

            # "Sobre quem": nomes no texto do ato; "Assinam": demais nomes so no PDF (ex.: Mesa Diretora)
            cat_destaque, nomes = detect_destaque_junqueiropolis(cfg, ementa)
            _, nomes_pdf = detect_destaque_junqueiropolis(cfg, pdf_txt[:6000]) if pdf_txt else ("", [])
            assinam = [n for n in nomes_pdf if n not in nomes]
            destaque_str = f" | 👤 {cat_destaque}: {', '.join(nomes)}" if nomes else ""
            simples = simplificar_juridiques(ementa)
            if simples.lower().startswith("ato oficial publicado"):
                frase = re.split(r"(?<=[a-z0-9”’\"])[.;]\s", ementa, maxsplit=1)[0][:200]
                frase = re.sub(r",?\s*portador[a]? d[oa] CPF[^,]*?(?:e d[oa] RG[^,]*)?,", ",", frase)
                for a_, b_ in (("Dispõe sobre a ", "Trata da "), ("Dispõe sobre o ", "Trata do "), ("Dispõe sobre", "Trata de"), ("Fica nomeado", "Nomeia"), ("Fica nomeada", "Nomeia"),
                               ("Fica autorizado", "Autoriza"), ("Fica designado", "Designa"), ("Fica criado", "Cria")):
                    if frase.startswith(a_):
                        frase = b_ + frase[len(a_):]
                        break
                simples = frase

            linhas = [f"📌 O que é (linguagem simples): {simples}"]
            linhas.append(f"📄 Resumo oficial: {ementa[:320]}")
            if nomes:
                linhas.append(f"👤 Sobre quem: {', '.join(nomes)}")
            if assinam:
                linhas.append(f"✍️ Também aparecem no PDF (assinam/votam): {', '.join(assinam)}")
            periodo = _periodo_em_dias(ementa + " " + pdf_txt[:3000])
            if periodo:
                linhas.append(f"🗓️ Período: {periodo}")
            valores = _valores_com_contexto(pdf_txt or ementa)
            if valores:
                linhas.append("💰 Valores no ato oficial:")
                linhas.extend(f"• {v}" for v in valores)
            else:
                linhas.append("💰 Valor: o ato não cita valor em R$")
            linhas.append(f"✍️ Autoria: {autoria or 'não informada'} | Situação: {situacao}")

            items.append({
                "id": item_id,
                "priority": 2,
                "etiqueta": f"LEIS / ATOS — JUNQUEIRÓPOLIS{destaque_str}",
                "tag_header": f"{badge} ⚖️ LEI / ATO DA CÂMARA{destaque_str}",
                "titulo": f"{nome_ato or cat_nome} ({data_dado})",
                "resumo": "\n".join(linhas),
                "fonte": "Câmara Municipal de Junqueirópolis — Legislação Oficial",
                "link": pdf_url or full_link,
                "pdf": pdf_url,
                "data_dado": data_dado,
                "aviso": "Resumo automático em linguagem simples — confira o PDF oficial antes de publicar.",
                "valor_fmt": valores[0].split(" — ")[0] if valores else "",
                "valor_para": valores[0].split("para: ", 1)[-1] if valores else "",
            })
            added += 1
            if added >= 2:
                break
    return items


# ---------------------------------------------------------------------------
# RELATÓRIO DE VIAGENS E GASTOS DOS VEREADORES DE JUNQUEIRÓPOLIS
# Onde foi, quanto custou, quem mais gastou nos últimos 2 anos (por mês / por dia)
# ---------------------------------------------------------------------------
def collect_viagens_junqueiropolis(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    cidade = cfg.get("cidades", {}).get("junqueiropolis", {})
    url = cidade.get("relatorio_viagens_url", "")
    if not url:
        return items
    badge = cidade.get("badge", "🟢 [JUNQUEIRÓPOLIS]")

    try:
        page = fetch_text(url, timeout=20)
    except Exception as e:
        print(f"[viagens_junq] Erro: {e}")
        return items

    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S | re.I)
    parsed_trips: List[Dict[str, Any]] = []
    gastos_por_vereador: Dict[str, float] = {}
    total_geral = 0.0

    for row in rows:
        link_m = re.search(r'href=["\']([^"\']*/portal/relatorio-viagem/\d+/[^"\']*)["\']', row, re.I)
        if not link_m:
            continue
        trip_link = abs_url(url, link_m.group(1))
        cells = [clean_html(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S | re.I)]
        row_txt = clean_html(row)
        num = cells[0] if len(cells) > 0 else "Viagem"
        data_v = cells[1] if len(cells) > 1 else fmt_dt()
        local = cells[2] if len(cells) > 2 else "Não informado"
        valor_str = cells[3] if len(cells) > 3 else ""
        valor_num = parse_brl(valor_str or row_txt)
        total_geral += valor_num

        # 1o: integrantes OFICIAIS da pagina da viagem (fonte mais confiavel)
        nomes: List[str] = []
        try:
            from dossier import _trip_details  # import tardio (evita import circular)
            det_row = _trip_details(trip_link, state) or {}
            if det_row.get("integrantes"):
                _, nomes = detect_destaque_junqueiropolis(cfg, " ; ".join(det_row["integrantes"]))
        except Exception as e:
            print(f"[viagens_junq] integrantes {trip_link}: {e}")
        # 2o (reserva): slug do link oficial + texto da linha
        slug_text = urllib.parse.unquote(trip_link).replace("-", " ").replace("/", " ")
        if not nomes:
            _, nomes = detect_destaque_junqueiropolis(cfg, slug_text + " " + row_txt)
        if not nomes:
            try:
                detail_txt = clean_html(fetch_text(trip_link, timeout=12))
                _, nomes = detect_destaque_junqueiropolis(cfg, detail_txt[:8000])
            except Exception:
                pass
        if nomes:
            cota = valor_num / len(nomes)
            for nm in nomes:
                gastos_por_vereador[nm] = gastos_por_vereador.get(nm, 0.0) + cota

        parsed_trips.append({
            "num": num,
            "data": data_v,
            "local": local,
            "valor_str": valor_str or fmt_brl(valor_num),
            "valor_num": valor_num,
            "link": trip_link,
            "nomes": nomes,
        })

    if not parsed_trips:
        return items

    # Ranking acumulado (meses desde posse jan/2025 até hoje)
    inicio_mandato = datetime(2025, 1, 1, tzinfo=TZ_SP)
    dias_corridos = max(1, (now_sp() - inicio_mandato).days)
    meses_corridos = max(1.0, dias_corridos / 30.44)
    ranking_lines: List[str] = []
    if gastos_por_vereador:
        top = [kv for kv in sorted(gastos_por_vereador.items(), key=lambda x: x[1], reverse=True) if kv[1] > 0][:5]
        ranking_lines.append("📊 Ranking parcial de gastos (viagens listadas no portal):")
        for pos, (nm, v) in enumerate(top, 1):
            ranking_lines.append(
                f"{pos}. {nm}: {fmt_brl(v)} (~{fmt_brl(v / meses_corridos)}/mês | ~{fmt_brl(v / dias_corridos)}/dia)"
            )

    # Envia as viagens novas (até 2 por execução para não poluir)
    added = 0
    for tr in parsed_trips:
        item_id = make_id("via", f"junq:{tr['link']}")
        if item_id in state["seen_ids"]:
            continue
        destaque_v = ", ".join(tr["nomes"]) if tr["nomes"] else "Ver no relatório oficial"
        dinfo = describe_event_date(tr["data"])
        resumo_parts = [
            f"👤 Vereador(es) em destaque: {destaque_v}",
            f"📍 Onde foi: {tr['local']}",
            f"💰 Quanto custou ao município: {tr['valor_str']}",
            f"📅 Data da viagem: {tr['data']}" + (f" ({dinfo['weekday']} — {'vai acontecer' if dinfo.get('days_ago', 0) < 0 else 'aconteceu'} {dinfo['ago']})" if dinfo["parsed"] else ""),
        ]
        if dinfo.get("is_weekend"):
            resumo_parts.append(
                f"⚠️ FINAL DE SEMANA: {dinfo['art']} {dinfo['weekday']}, dia {dinfo['date_fmt']} ({dinfo['ago']}), foi para {tr['local']}."
            )
        # Detalhes da pagina oficial da viagem: ida/volta, dias, quem foi, pedido/gasto/devolvido, PDF
        det: Dict[str, Any] = {}
        try:
            from dossier import _trip_details  # import tardio (evita import circular)
            det = _trip_details(tr["link"], state) or {}
        except Exception as e:
            print(f"[viagens_junq] detalhe {tr['link']}: {e}")
        try:
            ida = datetime.strptime(det.get("ida", ""), "%d/%m/%Y")
            volta = datetime.strptime(det.get("volta") or det["ida"], "%d/%m/%Y")
            dur = (volta.date() - ida.date()).days + 1
            ha = (now_sp().date() - volta.date()).days
            ha_txt = "hoje" if ha <= 0 else ("ontem" if ha == 1 else f"há {ha} dias")
            sem = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]
            resumo_parts.append(
                f"🗓️ Período: {det['ida']} ({sem[ida.weekday()]}) → {det.get('volta') or det['ida']} "
                f"({sem[volta.weekday()]}) = {dur} dia{'s' if dur != 1 else ''} | voltou {ha_txt}"
            )
            fds = [d for d in (ida + timedelta(days=i) for i in range(dur)) if d.weekday() >= 5]
            if fds and not dinfo.get("is_weekend"):
                resumo_parts.append(f"⚠️ FINAL DE SEMANA durante a viagem: {', '.join(d.strftime('%d/%m') for d in fds)}")
            if det.get("integrantes"):
                resumo_parts.append(f"👤 Quem foi (oficial): {', '.join(det['integrantes'])}")
            if det.get("utilizado"):
                v = f"💰 Gastou {fmt_brl(det['utilizado'])}"
                if det.get("requisitado"):
                    v += f" (pediu {fmt_brl(det['requisitado'])}"
                    v += f", devolveu {fmt_brl(det['devolvido'])})" if det.get("devolvido") else ")"
                v += f" ≈ {fmt_brl(det['utilizado'] / dur)}/dia"
                resumo_parts.append(v)
        except Exception:
            pass  # pagina sem as datas: fica so a data da lista oficial
        if ranking_lines:
            resumo_parts.append("")
            resumo_parts.extend(ranking_lines)
        resumo_parts.append(f"🔗 Portal completo de viagens: {url}")

        items.append({
            "id": item_id,
            "priority": 2,
            "etiqueta": f"VIAGENS / GASTOS — JUNQUEIRÓPOLIS ({destaque_v})",
            "tag_header": f"{badge} ✈️ VIAGEM E GASTO — 👤 {destaque_v}",
            "titulo": f"{tr['num']} — {tr['local']} ({tr['valor_str']})",
            "resumo": "\n".join(resumo_parts),
            "fonte": "Câmara Municipal de Junqueirópolis — Relatório Oficial de Viagens",
            "link": tr["link"],
            "data_dado": tr["data"],
            "aviso": "Sempre conferir o link oficial do relatório de viagens para evitar falso positivo.",
            "pdf": det.get("pdf", ""),
            "valor_fmt": tr["valor_str"],
            "valor_para": f"viagem de {destaque_v} para {tr['local']}",
        })
        added += 1
        if added >= 2:
            break

    return items


# ---------------------------------------------------------------------------
# ETIQUETA 2: PREFEITO / VEREADORES (com NOME EM DESTAQUE + CIDADE EM DESTAQUE)
# + ETIQUETA 6: NOTÍCIA RUIM (por palavra-chave, sempre PARA REVISAR)
# ---------------------------------------------------------------------------
def _extract_portal_news(portal_url: str, max_items: int = 6) -> List[Dict[str, str]]:
    results: List[Dict[str, str]] = []
    if not portal_url:
        return results
    page = fetch_text(portal_url, timeout=20)
    matches = re.findall(
        r'<a[^>]+href=["\']([^"\']*/portal/noticias/\d+/\d+/\d+/[^"\']+)["\'][^>]*>(.*?)</a>',
        page,
        re.S | re.I,
    )
    seen = set()
    for href, raw_inner in matches:
        full_link = abs_url(portal_url, href)
        if full_link in seen:
            continue
        seen.add(full_link)
        txt = clean_html(raw_inner)
        if len(txt) < 12:
            continue
        date_m = re.search(r"(\d{2}\s+[A-Z]{3}\s+\d{4}(?:\s*-\s*\d{2}h\d{2})?|\d{2}/\d{2}/\d{4})", txt)
        data_str = date_m.group(1) if date_m else fmt_dt()
        clean_title = re.sub(
            r"^(?:Há\s+\d+\s+\w+\s+|\d{2}\s+[A-Z]{3}\s+\d{4}\s*-\s*\d{2}h\d{2}\s+)+",
            "",
            txt,
            flags=re.I,
        )
        clean_title = re.sub(r"^[A-Z]{3}\s+\d{2}\s+", "", clean_title).strip()
        results.append({
            "link": full_link,
            "titulo": (clean_title or txt)[:200],
            "data": data_str,
        })
        if len(results) >= max_items:
            break
    return results


def _fetch_google_news_rss(query: str, max_items: int = 8) -> List[Dict[str, str]]:
    encoded = urllib.parse.quote(query)
    url = f"https://news.google.com/rss/search?q={encoded}&hl=pt-BR&gl=BR&ceid=BR:pt-419"
    xml_txt = fetch_text(url, timeout=18)
    root = ET.fromstring(xml_txt)
    out: List[Dict[str, str]] = []
    for item in root.findall("./channel/item")[:max_items]:
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        source_el = item.find("source")
        source_name = (source_el.text or "Google News RSS").strip() if source_el is not None else "Google News RSS"
        out.append({
            "titulo": title,
            "link": link,
            "data": pub or fmt_dt(),
            "fonte": source_name,
        })
    return out


def collect_prefeito_vereadores_e_noticia_ruim(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    pv_cfg = cfg.get("etiqueta_prefeito_vereadores", {})
    termos_pref_drac = [norm_text(t) for t in pv_cfg.get("termos_prefeito_dracena", []) if t.strip()]
    bad_keywords = [norm_text(k) for k in cfg.get("etiqueta_noticia_ruim", {}).get("palavras_chave", []) if k.strip()]

    junq = cfg["cidades"]["junqueiropolis"]
    drac = cfg["cidades"]["dracena"]
    junq_badge = junq.get("badge", "🟢 [JUNQUEIRÓPOLIS]")
    drac_badge = drac.get("badge", "🔵 [DRACENA]")

    # 1) Portais oficiais de Junqueirópolis (Prefeitura + Câmara)
    for src_key, fonte_nome, url, include_all_camara in [
        ("pref_junq", "Prefeitura de Junqueirópolis (Oficial)", junq.get("noticias_prefeitura_url"), False),
        ("cm_junq", "Câmara Municipal de Junqueirópolis (Oficial)", junq.get("noticias_camara_url"), True),
    ]:
        if not url:
            continue
        try:
            news_list = _extract_portal_news(url, max_items=2 if include_all_camara else 6)
        except Exception as e:
            print(f"[{src_key}] Erro: {e}")
            continue

        for n in news_list:
            nt = norm_text(n["titulo"])
            cat_destaque, nomes = detect_destaque_junqueiropolis(cfg, n["titulo"])
            matched_bad = [k for k in bad_keywords if k in nt]

            if nomes or include_all_camara:
                item_id = make_id("pv", f"{src_key}:{n['link']}")
                if item_id in state["seen_ids"]:
                    continue
                if nomes:
                    destaque_txt = f"{cat_destaque}: {', '.join(nomes)}"
                    header = f"{junq_badge} 👤 {destaque_txt}"
                else:
                    destaque_txt = "VEREADORES / CÂMARA"
                    header = f"{junq_badge} 🏛️ VEREADORES / CÂMARA"
                items.append({
                    "id": item_id,
                    "priority": 2,
                    "etiqueta": f"JUNQUEIRÓPOLIS — {destaque_txt}",
                    "tag_header": header,
                    "titulo": n["titulo"],
                    "resumo": (
                        f"Publicação oficial em {fonte_nome}.\n"
                        + (f"👤 Em destaque na notícia: {', '.join(nomes)}\n" if nomes else "")
                        + f"🔗 Transparência/Gastos Prefeitura: {junq.get('transparencia_prefeitura_url', '')}"
                    ).strip(),
                    "fonte": fonte_nome,
                    "link": n["link"],
                    "data_dado": n["data"],
                    "aviso": "Só publica após sua aprovação.",
                })
            elif matched_bad:
                item_id = make_id("nr", f"{src_key}:{n['link']}")
                if item_id not in state["seen_ids"]:
                    items.append({
                        "id": item_id,
                        "priority": 2,
                        "etiqueta": "NOTÍCIA RUIM JUNQUEIRÓPOLIS — PARA REVISAR",
                        "tag_header": f"{junq_badge} ⚠️ NOTÍCIA RUIM — PARA REVISAR",
                        "titulo": n["titulo"],
                        "resumo": f"Palavra-chave detectada: {', '.join(matched_bad[:3])}. Item enviado exclusivamente PARA REVISAR.",
                        "fonte": fonte_nome,
                        "link": n["link"],
                        "data_dado": n["data"],
                        "aviso": "PARA REVISAR — nunca publica sozinho.",
                    })

    # 2) Portal oficial de Dracena (destaque AZUL para nunca confundir com Junqueirópolis)
    drac_url = drac.get("noticias_prefeitura_url")
    if drac_url:
        try:
            for n in _extract_portal_news(drac_url, max_items=6):
                nt = norm_text(n["titulo"])
                matched_bad = [k for k in bad_keywords if k in nt]
                matched_pref = any(t in nt for t in termos_pref_drac)
                if matched_pref:
                    item_id = make_id("pv", f"pref_drac:{n['link']}")
                    if item_id not in state["seen_ids"]:
                        items.append({
                            "id": item_id,
                            "priority": 2,
                            "etiqueta": "PREFEITO — DRACENA",
                            "tag_header": f"{drac_badge} 🏛️ PREFEITO / PREFEITURA",
                            "titulo": n["titulo"],
                            "resumo": "Publicação oficial detectada na Prefeitura de Dracena.",
                            "fonte": "Prefeitura de Dracena (Oficial)",
                            "link": n["link"],
                            "data_dado": n["data"],
                            "aviso": "Só publica após sua aprovação.",
                        })
                elif matched_bad:
                    item_id = make_id("nr", f"pref_drac:{n['link']}")
                    if item_id not in state["seen_ids"]:
                        items.append({
                            "id": item_id,
                            "priority": 2,
                            "etiqueta": "NOTÍCIA RUIM DRACENA — PARA REVISAR",
                            "tag_header": f"{drac_badge} ⚠️ NOTÍCIA RUIM — PARA REVISAR",
                            "titulo": n["titulo"],
                            "resumo": f"Palavra-chave detectada: {', '.join(matched_bad[:3])}. PARA REVISAR.",
                            "fonte": "Prefeitura de Dracena (Oficial)",
                            "link": n["link"],
                            "data_dado": n["data"],
                            "aviso": "PARA REVISAR — nunca publica sozinho.",
                        })
        except Exception as e:
            print(f"[pref_drac] Erro: {e}")

    # 3) (Removido em 13/12/2026) Google News: nao e fonte oficial. So portais oficiais acima.

    return items


# ---------------------------------------------------------------------------
# ETIQUETA 4: CHUVA CHEGANDO ("previsão de chuva em cerca de 40 min", nunca "vai chover")
# ETIQUETA 5: VENTO CHEGANDO (sempre "previsão", com velocidade)
# ---------------------------------------------------------------------------
def collect_chuva_e_vento(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    chuva_cfg = cfg.get("etiqueta_chuva", {})
    vento_cfg = cfg.get("etiqueta_vento", {})
    rain_min = float(chuva_cfg.get("precipitacao_min_mm", 0.5))
    rain_cd = float(chuva_cfg.get("cooldown_horas", 2))
    wind_min = float(vento_cfg.get("velocidade_min_kmh", 35.0))
    gust_min = float(vento_cfg.get("rajada_min_kmh", 50.0))
    wind_cd = float(vento_cfg.get("cooldown_horas", 2))

    agora = now_sp()
    for cid_key, cidade in cfg.get("cidades", {}).items():
        badge = cidade.get("badge", f"[{cidade['sigla']}]")
        url = (
            "https://api.open-meteo.com/v1/forecast"
            f"?latitude={cidade['lat']}&longitude={cidade['lon']}"
            "&minutely_15=precipitation,wind_speed_10m,wind_gusts_10m"
            "&forecast_days=1&timezone=America%2FSao_Paulo"
        )
        try:
            data = fetch_json(url, timeout=18)
        except Exception as e:
            print(f"[meteo:{cid_key}] Erro Open-Meteo: {e}")
            continue

        m15 = data.get("minutely_15", {})
        times = m15.get("time", [])
        precs = m15.get("precipitation", [])
        winds = m15.get("wind_speed_10m", [])
        gusts = m15.get("wind_gusts_10m", [])

        max_prec = 0.0
        prec_slot = ""
        max_wind = 0.0
        max_gust = 0.0
        wind_slot = ""

        for t_str, p, w, g in zip(times, precs, winds, gusts):
            try:
                slot_dt = datetime.fromisoformat(t_str).replace(tzinfo=TZ_SP)
            except Exception:
                continue
            delta_min = (slot_dt - agora).total_seconds() / 60.0
            if 20 <= delta_min <= 60:
                p_val = float(p or 0.0)
                w_val = float(w or 0.0)
                g_val = float(g or 0.0)
                if p_val > max_prec:
                    max_prec = p_val
                    prec_slot = slot_dt.strftime("%d/%m/%Y %H:%M")
                if w_val > max_wind or g_val > max_gust:
                    max_wind = max(max_wind, w_val)
                    max_gust = max(max_gust, g_val)
                    wind_slot = slot_dt.strftime("%d/%m/%Y %H:%M")

        if max_prec >= rain_min and not in_cooldown(state, f"chuva:{cid_key}", rain_cd):
            item_id = make_id("ch", f"{cid_key}:{prec_slot}")
            if item_id not in state["seen_ids"]:
                set_cooldown(state, f"chuva:{cid_key}")
                items.append({
                    "id": item_id,
                    "priority": 2,
                    "etiqueta": f"CHUVA CHEGANDO — {cidade['sigla']}",
                    "tag_header": f"{badge} 🌧️ CHUVA CHEGANDO",
                    "titulo": f"Previsão de chuva em cerca de 40 min em {cidade['nome']}",
                    "resumo": (
                        f"Há previsão de chuva em cerca de 40 min para {cidade['nome']} "
                        f"(volume estimado de {max_prec:.1f} mm/15min por volta de {prec_slot})."
                    ),
                    "fonte": "Open-Meteo (Modelo Meteorológico Oficial)",
                    "link": "https://open-meteo.com/",
                    "data_dado": fmt_dt(agora),
                    "aviso": "Previsão meteorológica — pode errar ou mudar.",
                })

        if (max_wind >= wind_min or max_gust >= gust_min) and not in_cooldown(state, f"vento:{cid_key}", wind_cd):
            item_id = make_id("vt", f"{cid_key}:{wind_slot}")
            if item_id not in state["seen_ids"]:
                set_cooldown(state, f"vento:{cid_key}")
                items.append({
                    "id": item_id,
                    "priority": 2,
                    "etiqueta": f"VENTO CHEGANDO — {cidade['sigla']}",
                    "tag_header": f"{badge} 💨 VENTO CHEGANDO",
                    "titulo": f"Previsão de vento forte em {cidade['nome']} ({max_wind:.0f} km/h)",
                    "resumo": (
                        f"Previsão de vento para {cidade['nome']} por volta de {wind_slot}: "
                        f"velocidade prevista de {max_wind:.0f} km/h, com rajadas previstas de até {max_gust:.0f} km/h."
                    ),
                    "fonte": "Open-Meteo (Modelo Meteorológico Oficial)",
                    "link": "https://open-meteo.com/",
                    "data_dado": fmt_dt(agora),
                    "aviso": "Previsão meteorológica — pode errar ou mudar.",
                })

    return items


# ---------------------------------------------------------------------------
# ETIQUETA 7: COVID NA ALTA PAULISTA (SEADE / SES-SP)
# ---------------------------------------------------------------------------
def collect_covid_alta_paulista(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    covid_cfg = cfg.get("etiqueta_covid", {})
    csv_url = covid_cfg.get("seade_csv_url")
    cidades_alvo = set(covid_cfg.get("municipios_alta_paulista", []))
    if not csv_url or not cidades_alvo:
        return items

    cache = state.setdefault("covid_cache", {})
    hoje = now_sp().strftime("%Y-%m-%d")
    if cache.get("tentou_em") == hoje:
        return items  # 1x por dia: o arquivo do SEADE e semanal e grande (38 MB)
    cache["tentou_em"] = hoje
    try:
        head_req = urllib.request.Request(csv_url, headers=HEADERS, method="HEAD")
        with urllib.request.urlopen(head_req, timeout=15) as hr:
            last_mod = hr.headers.get("Last-Modified", "") or ""
            etag = hr.headers.get("ETag", "") or ""
        if last_mod and last_mod == cache.get("last_modified") and cache.get("last_date"):
            return items
    except Exception as e:
        print(f"[covid] Aviso HEAD: {e}")
        last_mod, etag = "", ""

    try:
        req = urllib.request.Request(csv_url, headers=HEADERS)
        by_date: Dict[str, Dict[str, int]] = {}
        with urllib.request.urlopen(req, timeout=45) as resp:
            text_stream = io.TextIOWrapper(resp, encoding="utf-8", errors="ignore")
            reader = csv.DictReader(text_stream, delimiter=";")
            for row in reader:
                mun = (row.get("nome_munic") or "").strip()
                if mun not in cidades_alvo:
                    continue
                dt_str = (row.get("datahora") or "").strip()
                if not dt_str:
                    continue
                try:
                    novos = int(float((row.get("casos_novos") or "0").replace(",", ".")))
                except Exception:
                    novos = 0
                by_date.setdefault(dt_str, {})[mun] = novos
    except Exception as e:
        print(f"[covid] Erro download/parse SEADE: {e}")
        return items

    dates = sorted(by_date.keys())
    if len(dates) < 2:
        return items

    latest_date = dates[-1]
    prev_date = dates[-2]
    latest_total = sum(by_date[latest_date].values())
    prev_total = sum(by_date[prev_date].values())

    cache["last_modified"] = last_mod
    cache["etag"] = etag
    cache["last_date"] = latest_date
    cache["last_totals"] = by_date[latest_date]

    item_id = make_id("cov", f"seade:{latest_date}:{latest_total}")
    if item_id in state["seen_ids"]:
        return items

    if latest_total > prev_total:
        tendencia = (
            f"Os dados oficiais indicam aumento nos casos novos semanais na Alta Paulista: "
            f"{latest_total} casos na semana de {latest_date} contra {prev_total} na semana anterior ({prev_date})."
        )
    elif latest_total < prev_total:
        tendencia = (
            f"Os dados oficiais indicam queda nos casos novos semanais na Alta Paulista: "
            f"{latest_total} casos na semana de {latest_date} contra {prev_total} na semana anterior ({prev_date})."
        )
    else:
        tendencia = (
            f"Os dados oficiais indicam estabilidade nos casos novos semanais na Alta Paulista: "
            f"{latest_total} casos na semana de {latest_date} (mesmo total de {prev_date})."
        )

    destaques = sorted(
        [(m, c) for m, c in by_date[latest_date].items() if c > 0],
        key=lambda x: x[1],
        reverse=True,
    )[:5]
    detalhes = ", ".join(f"{m}: {c}" for m, c in destaques) if destaques else "Sem novos casos registrados nesta semana."

    items.append({
        "id": item_id,
        "priority": 3,
        "etiqueta": "COVID NA ALTA PAULISTA",
        "tag_header": "🟣 [ALTA PAULISTA] 🩺 COVID — DADOS OFICIAIS",
        "titulo": f"Boletim oficial SEADE/SES-SP ({latest_date})",
        "resumo": f"{tendencia}\nMunicípios com registro: {detalhes}",
        "fonte": "Fundação SEADE / Secretaria de Estado da Saúde de SP (Dados Oficiais)",
        "link": "https://repositorio.seade.gov.br/dataset/covid-19-semanal",
        "data_dado": latest_date,
        "aviso": "Dados oficiais de saúde podem ter atraso de notificação.",
    })
    return items


def collect_gastos_prefeito_tcesp(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Monitora os gastos oficiais da Prefeitura de Junqueirópolis via API do TCE-SP (onde vai cada real)."""
    items: List[Dict[str, Any]] = []
    junq = cfg.get("cidades", {}).get("junqueiropolis", {})
    badge = junq.get("badge", "🟢 [JUNQUEIRÓPOLIS]")

    res = summarize_prefeitura_gastos("junqueiropolis", orgao_filter="PREFEITURA")
    if not res:
        return items

    item_id = make_id("tce", f"junq:{res['ano']}:{res['mes']}")
    if item_id in state["seen_ids"]:
        return items

    resumo_lines = [
        f"👤 Gestão: Neto Furini (Prefeitura Municipal de Junqueirópolis)",
        f"📅 Mês oficial mais recente no TCE-SP: {res['mes_nome']}/{res['ano']}",
        f"💰 Total PAGO no mês: {res['total_pago_fmt']}",
        f"📄 Total EMPENHADO no mês: {res['total_empenhado_fmt']}",
        "",
        "🏦 Para onde foi o dinheiro (Top 5 fornecedores pagos):",
    ]
    for idx, (nm, val_fmt) in enumerate(res["top_fornecedores"], 1):
        resumo_lines.append(f"{idx}. {nm}: {val_fmt}")

    if res["maiores_pagamentos"]:
        resumo_lines.append("")
        resumo_lines.append("🔎 Maiores pagamentos individuais:")
        for pg in res["maiores_pagamentos"][:3]:
            pinfo = describe_event_date(pg["data"])
            when_txt = f" ({pinfo['weekday']}, {pinfo['ago']})" if pinfo["parsed"] else ""
            wk_txt = f" — ⚠️ FINAL DE SEMANA ({pinfo['art']} {pinfo['weekday']}!)" if pinfo.get("is_weekend") else ""
            resumo_lines.append(
                f"• {pg['data']}{when_txt} | {pg['fornecedor']} — {pg['valor_fmt']} (Empenho {pg['empenho']}){wk_txt}"
            )
    resumo_lines.append(f"🔗 Conferir dados brutos no TCE-SP: {res['api_url']}")

    items.append({
        "id": item_id,
        "priority": 2,
        "etiqueta": "GASTOS PREFEITO / PREFEITURA — JUNQUEIRÓPOLIS (TCE-SP)",
        "tag_header": f"{badge} 💰 GASTOS DO PREFEITO (TCE-SP — ONDE VAI CADA REAL)",
        "titulo": f"Despesas oficiais da Prefeitura de Junqueirópolis — {res['mes_nome']}/{res['ano']} ({res['total_pago_fmt']})",
        "resumo": "\n".join(resumo_lines),
        "fonte": "Tribunal de Contas do Estado de São Paulo (TCE-SP — API Oficial)",
        "link": res["portal_url"],
        "data_dado": f"{res['mes_nome']}/{res['ano']}",
        "aviso": "Dados oficiais do TCE-SP (sempre verificar no link oficial para evitar falso positivo).",
    })
    return items


def fetch_pncp_junqueiropolis(max_results: int = 10) -> List[Dict[str, Any]]:
    """
    Consulta a API oficial do PNCP (Portal Nacional de Contratações Públicas)
    filtrando ESTRITAMENTE por município = Junqueirópolis/SP (nada de outras cidades).
    Cobre Editais, Atas de Registro de Preços e Contratos.
    """
    url = (
        "https://pncp.gov.br/api/search/"
        "?q=junqueiropolis&tipos_documento=edital%7Cata%7Ccontrato"
        "&ordenacao=-data&pagina=1&tam_pagina=10"
    )
    data = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers={**HEADERS, "Accept": "application/json", "Connection": "close"})
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.loads(r.read().decode("utf-8", errors="ignore"))
            break
        except Exception as e:
            print(f"[pncp] Tentativa {attempt + 1} erro API PNCP: {e}")
    if not data:
        return []

    filtered: List[Dict[str, Any]] = []
    for it in data.get("items", []) or []:
        mun = norm_text(str(it.get("municipio_nome") or ""))
        uf = str(it.get("uf") or "").strip().upper()
        orgao = norm_text(str(it.get("orgao_nome") or ""))
        # Filtro estrito: somente Junqueirópolis/SP (nunca outras cidades!)
        if not ((mun == "junqueiropolis" and uf == "SP") or "junqueiropolis" in orgao):
            continue

        item_url = str(it.get("item_url") or "").strip()
        if item_url.startswith("/compras/"):
            public_link = "https://pncp.gov.br/app/editais/" + item_url[len("/compras/"):]
        elif item_url.startswith("/"):
            public_link = "https://pncp.gov.br/app" + item_url
        else:
            public_link = "https://pncp.gov.br/app/buscar/todos?q=junqueiropolis&pagina=1"

        doc_type = str(it.get("document_type") or "documento").upper()
        tipo_label = {"EDITAL": "EDITAL / LICITAÇÃO", "ATA": "ATA DE REGISTRO DE PREÇOS", "CONTRATO": "CONTRATO"}.get(doc_type, doc_type)
        val = it.get("valor_global")
        val_fmt = fmt_brl(float(val)) if isinstance(val, (int, float)) and val > 0 else ""
        dt_raw = str(it.get("data_publicacao_pncp") or "")[:10]
        if re.match(r"^\d{4}-\d{2}-\d{2}$", dt_raw):
            y, m, d = dt_raw.split("-")
            dt_fmt = f"{d}/{m}/{y}"
        else:
            dt_fmt = fmt_dt()

        filtered.append({
            "id_pncp": str(it.get("id") or item_url),
            "tipo": tipo_label,
            "titulo": str(it.get("title") or "Contratação Pública").strip(),
            "orgao": str(it.get("orgao_nome") or "Município de Junqueirópolis").strip(),
            "descricao": str(it.get("description") or "").strip(),
            "valor_fmt": val_fmt,
            "data": dt_fmt,
            "link": public_link,
        })
        if len(filtered) >= max_results:
            break
    return filtered


def collect_pncp_junqueiropolis(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Coletor PNCP estritamente para Junqueirópolis/SP (Editais, Atas e Contratos)."""
    items: List[Dict[str, Any]] = []
    junq = cfg.get("cidades", {}).get("junqueiropolis", {})
    badge = junq.get("badge", "🟢 [JUNQUEIRÓPOLIS]")

    pncp_rows = fetch_pncp_junqueiropolis(max_results=6)
    added = 0
    for row in pncp_rows:
        item_id = make_id("pncp", f"junq:{row['id_pncp']}")
        if item_id in state["seen_ids"]:
            continue
        desc_short = row["descricao"][:300]
        simples = simplificar_juridiques(f"{row['titulo']} {desc_short}")
        # "Para que" em poucas palavras: o objeto oficial ate a primeira virgula/ponto
        para_que = re.split(r"[,;.]\s", row["descricao"].strip(), maxsplit=1)[0][:160].strip()
        para_que = para_que[:1].upper() + para_que[1:].lower() if para_que else ""
        if para_que and (not simples or simples.lower().startswith("ato oficial publicado")):
            quem = "A Prefeitura" if re.search(r"munic[ií]pio de|prefeitura", row["orgao"], re.I) else f"O órgão {row['orgao'].title()}"
            verbo = {"EDITAL / LICITAÇÃO": f"{quem} abriu licitação para",
                     "ATA DE REGISTRO DE PREÇOS": f"{quem} fez lista de preços combinada (compra quando precisar) para",
                     "CONTRATO": f"{quem} assinou contrato para"}.get(row["tipo"], f"{quem}: contratação para")
            simples = f"{verbo}: {para_que[:1].lower() + para_que[1:]}."
        resumo_lines = [
            f"🏛️ Órgão: {row['orgao']}",
            f"📌 Em linguagem simples: {simples}",
        ]
        if row["valor_fmt"]:
            resumo_lines.append(f"💰 Valor: {row['valor_fmt']}" + (f" — para: {para_que}" if para_que else ""))
        else:
            resumo_lines.append("💰 Valor: não informado no PNCP para este item (confira no link oficial)")
        if desc_short:
            resumo_lines.append(f"📄 Objeto: {desc_short}")

        titulo_card = f"{row['titulo']}" + (f" ({row['valor_fmt']})" if row["valor_fmt"] else "")
        items.append({
            "id": item_id,
            "priority": 2,
            "etiqueta": f"PNCP {row['tipo']} — JUNQUEIRÓPOLIS",
            "tag_header": f"{badge} 📑 PNCP — {row['tipo']}",
            "titulo": titulo_card,
            "resumo": "\n".join(resumo_lines),
            "fonte": "PNCP — Portal Nacional de Contratações Públicas (Oficial)",
            "link": row["link"],
            "data_dado": row["data"],
            "aviso": "Somente Junqueirópolis/SP — conferir no link oficial do PNCP antes de publicar.",
            "valor_fmt": row["valor_fmt"],
            "valor_para": para_que,
        })
        added += 1
        if added >= 3:
            break
    return items



# ---------------------------------------------------------------------------
# REGIAO (ALTA PAULISTA): noticias dos sites OFICIAIS das prefeituras da regiao.
# Nao vira card na fila (evita enxurrada): alimenta os resumos "Regiao" e "Geral".
# ---------------------------------------------------------------------------
_MES_ABREV = {"JAN": 1, "FEV": 2, "MAR": 3, "ABR": 4, "MAI": 5, "JUN": 6, "JUL": 7, "AGO": 8, "SET": 9,
              "OUT": 10, "NOV": 11, "DEZ": 12}


def _data_noticia(texto: str, titulo: str = "") -> str:
    """Data REAL da noticia (dd/mm/aaaa) ou '' — nunca inventa e nunca pega a data do rodape do site."""
    m = re.search(r"\b(\d{1,2})\s+(?:de\s+)?(JAN|FEV|MAR|ABR|MAI|JUN|JUL|AGO|SET|OUT|NOV|DEZ)[A-ZÇa-zç]*\.?\s+(?:de\s+)?(\d{4})\b",
                  texto, re.I)
    if m:
        return f"{int(m.group(1)):02d}/{_MES_ABREV[m.group(2).upper()]:02d}/{m.group(3)}"
    if titulo:  # dd/mm/aaaa so se estiver perto do titulo da noticia
        i = texto.find(titulo[:25])
        if i >= 0:
            m = re.search(r"\b(\d{2})/(\d{2})/(20\d{2})\b", texto[max(0, i - 300):i + 600])
            if m:
                return f"{m.group(1)}/{m.group(2)}/{m.group(3)}"
    return ""


def _detalhe_noticia(link: str, latin1: bool = False) -> Dict[str, str]:
    try:
        if latin1:
            pg = urllib.request.urlopen(urllib.request.Request(link, headers=HEADERS), timeout=12).read().decode("latin-1")
        else:
            pg = fetch_text(link, timeout=12)
    except Exception as e:
        print(f"[regiao] {link}: {e}")
        return {}
    texto = clean_html(pg)
    titulo_m = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)', pg, re.I) or \
        re.search(r"<h1[^>]*>(.*?)</h1>", pg, re.S | re.I)
    titulo = clean_html(html.unescape(titulo_m.group(1))).strip() if titulo_m else ""
    if not titulo or titulo.lower().startswith("prefeitura municipal"):
        for h in re.findall(r"<h[12][^>]*>(.*?)</h[12]>", pg, re.S | re.I):
            h = clean_html(html.unescape(h)).strip()
            if len(h) > 15 and not h.lower().startswith("prefeitura municipal"):
                titulo = h
                break
    og = re.search(r'<meta[^>]+(?:property|name)=["\'](?:og:description|description)["\'][^>]+content=["\']([^"\']{20,})',
                   pg, re.I)
    resumo = html.unescape(og.group(1)).strip() if og else ""
    if (not resumo or "prefeitura municipal de" in resumo.lower()[:40]) and titulo:
        i = texto.rfind(titulo[:25])  # 1o paragrafo depois da ULTIMA vez que o titulo aparece
        resto = texto[i + len(titulo):] if i >= 0 else ""
        resto = re.sub(r"^\W*\d{2}/\d{2}/\d{4}\s*(?:às\s*\d{1,2}:\d{2})?\s*(?:-\s*\d+)?\s*", "", resto)
        resumo = resto[:400].strip()
    resumo = re.sub(r"\?{2,}|\*", "", resumo).strip()
    return {"data": _data_noticia(texto, titulo), "resumo": resumo[:400], "titulo": titulo}


def _lista_pauliceia(url: str, max_items: int) -> List[Dict[str, str]]:
    raw = urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=20).read().decode("latin-1")
    out, vistos = [], set()
    for m in re.finditer(r'href="([^"]*noticias_ver/(\d+))"', raw):
        if m.group(2) in vistos:
            continue
        vistos.add(m.group(2))
        alt = re.search(r'alt="([^"]{10,})"', raw[m.end():m.end() + 600])
        out.append({"titulo": html.unescape(alt.group(1)).strip() if alt else "", "link": abs_url(url, m.group(1))})
        if len(out) >= max_items:
            break
    return out


def collect_regiao(cfg: Dict[str, Any], state: Dict[str, Any], por_cidade: int = 4) -> List[Dict[str, Any]]:
    banco = state.setdefault("regiao_news", [])
    conhecidos = {n["link"] for n in banco}
    novos = 0
    for cid in cfg.get("cidades_regiao", []):
        try:
            if cid.get("tipo") == "pauliceia":
                lista = _lista_pauliceia(cid["url"], por_cidade)
            else:
                lista = _extract_portal_news(cid["url"], max_items=por_cidade)
        except Exception as e:
            print(f"[regiao:{cid['nome']}] Erro: {e}")
            continue
        for n in lista:
            if n["link"] in conhecidos:
                continue
            det = _detalhe_noticia(n["link"], latin1=cid.get("tipo") == "pauliceia")
            banco.append({
                "cidade": cid["nome"],
                "titulo": (det.get("titulo") or n.get("titulo") or "").strip(),
                "resumo": det.get("resumo", ""),
                "data": det.get("data", ""),  # vazio = o site nao informa a data
                "link": n["link"],
                "visto_em": fmt_dt(),
            })
            conhecidos.add(n["link"])
            novos += 1
    del banco[:-150]  # guarda as 150 mais recentes
    if novos:
        print(f"[regiao] {novos} noticia(s) oficial(is) nova(s) da regiao")
    return []  # nao gera cards na fila


# ---------------------------------------------------------------------------
# IMPRENSA REGIONAL (NAO OFICIAL): jornais/portais da Alta Paulista e G1 regional.
# Sempre rotulada como "nao oficial — conferir". Nao vira card: alimenta os resumos.
# ---------------------------------------------------------------------------
def _norm_simples(t: str) -> str:
    import unicodedata
    return unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower()


def _menciona_regiao(texto: str, cidades: List[str]) -> List[str]:
    nt = _norm_simples(texto)
    return [c for c in cidades if re.search(rf"\b{re.escape(_norm_simples(c))}\b", nt)]


def _ler_rss(url: str, max_items: int = 40) -> List[Dict[str, str]]:
    from email.utils import parsedate_to_datetime
    xml_txt = fetch_text(url, timeout=20)
    out: List[Dict[str, str]] = []
    for bloco in re.findall(r"<item\b.*?</item>", xml_txt, re.S | re.I)[:max_items]:
        def tag(nome: str) -> str:
            m = re.search(rf"<{nome}[^>]*>(.*?)</{nome}>", bloco, re.S | re.I)
            v = m.group(1) if m else ""
            v = re.sub(r"^<!\[CDATA\[|\]\]>$", "", v.strip())
            return html.unescape(clean_html(v)).strip()
        data = ""
        try:
            data = parsedate_to_datetime(tag("pubDate")).astimezone(TZ_SP).strftime("%d/%m/%Y")
        except Exception:
            pass
        out.append({"titulo": tag("title"), "link": tag("link"), "data": data, "resumo": tag("description")[:400]})
    return out


def _ler_wp_api(feed_url: str, max_items: int = 20) -> List[Dict[str, str]]:
    """Reserva p/ sites WordPress que barram o /feed/ para servidores: API publica /wp-json/wp/v2/posts."""
    base = re.sub(r"/feed/?$", "", feed_url.rstrip("/"))
    raw = fetch_text(f"{base}/wp-json/wp/v2/posts?per_page={max_items}&_fields=title,link,date,excerpt,content", timeout=25)
    out = []
    for p in json.loads(raw):
        d = str(p.get("date", ""))[:10]
        data = f"{d[8:10]}/{d[5:7]}/{d[:4]}" if re.match(r"\d{4}-\d{2}-\d{2}", d) else ""
        out.append({"titulo": html.unescape(clean_html((p.get("title") or {}).get("rendered", ""))).strip(),
                    "link": p.get("link", ""), "data": data,
                    "resumo": (html.unescape(clean_html((p.get("excerpt") or {}).get("rendered", ""))).strip()
                               or html.unescape(clean_html((p.get("content") or {}).get("rendered", ""))).strip())[:400]})
    return out


def _ler_g1(url: str, max_items: int = 20) -> List[Dict[str, str]]:
    pg = fetch_text(url, timeout=25)
    out: List[Dict[str, str]] = []
    vistos = set()
    for m in re.finditer(r'<a[^>]*href="(https://g1\.globo\.com/[^"]*/noticia/(\d{4})/(\d{2})/(\d{2})/([^"]+?)\.ghtml)"[^>]*>(.*?)</a>',
                         pg, re.S):
        link = m.group(1)
        if link in vistos:
            continue
        titulo = re.sub(r"\s+", " ", html.unescape(clean_html(m.group(6)))).strip()
        if len(titulo) < 15:  # link de foto: titulo pelo endereco
            titulo = m.group(5).replace("-", " ").capitalize()
        vistos.add(link)
        out.append({"titulo": titulo, "link": link, "data": f"{m.group(4)}/{m.group(3)}/{m.group(2)}", "resumo": ""})
        if len(out) >= max_items:
            break
    return out


def collect_imprensa_regional(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    banco = state.setdefault("imprensa_news", [])
    descartados = state.setdefault("imprensa_descartados", [])
    conhecidos = {n["link"] for n in banco} | set(descartados)
    cidades = cfg.get("cidades_alta_paulista", [])
    novos = 0
    for fonte in cfg.get("imprensa_regional", []):
        try:
            itens = _ler_rss(fonte["url"]) if fonte.get("tipo") == "rss" else _ler_g1(fonte["url"])
        except Exception as e:
            itens = []
            if fonte.get("tipo") == "rss" and "/feed" in fonte["url"]:
                try:  # feed barrado (ex.: 403 para servidores): tenta a API publica do WordPress
                    itens = _ler_wp_api(fonte["url"])
                    print(f"[imprensa:{fonte['nome']}] feed falhou ({e}); usei a API do site: {len(itens)} itens")
                except Exception as e2:
                    print(f"[imprensa:{fonte['nome']}] Erro: {e} / API: {e2}")
            else:
                print(f"[imprensa:{fonte['nome']}] Erro: {e}")
            if not itens:
                continue
        for n in itens:
            if not n.get("link") or n["link"] in conhecidos or not n.get("titulo"):
                continue
            if not n.get("resumo") and fonte.get("tipo") == "g1":  # G1: a cidade costuma estar no resumo
                try:
                    og = re.search(r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)',
                                   fetch_text(n["link"], timeout=12), re.I)
                    n["resumo"] = html.unescape(og.group(1)).strip() if og else ""
                except Exception:
                    pass
            cits = _menciona_regiao(f"{n['titulo']} {n.get('resumo', '')}", cidades)
            if fonte.get("filtrar_regiao") and not cits:
                descartados.append(n["link"])  # nao e da Alta Paulista: nao consulta de novo
                conhecidos.add(n["link"])
                continue
            banco.append({"fonte": fonte["nome"], "titulo": n["titulo"], "resumo": n.get("resumo", "")[:400],
                          "data": n.get("data", ""), "link": n["link"], "cidades": cits, "visto_em": fmt_dt()})
            conhecidos.add(n["link"])
            novos += 1
    del banco[:-250]
    del descartados[:-600]
    if novos:
        print(f"[imprensa] {novos} noticia(s) nova(s) da imprensa regional (nao oficial)")
    return []


# ---------------------------------------------------------------------------
# PROPOSICOES DA CAMARA (dados abertos oficiais + autor da pagina)
# Card: projeto novo e decisao (aprovado/rejeitado/vetado/retirado). Indicacoes/requerimentos/mocoes: so resumos.
# O voto de cada vereador NAO e publicado pela Camara (so "Votado").
# ---------------------------------------------------------------------------
_PROP_PROJETOS = ("PL", "PLC", "PRE", "E-LOM", "EMEN", "VTO", "PDL")
_PROP_PEDIDOS = ("IND", "REQ", "MOC")
_PROP_URL = "https://www.cmjunqueiropolis.sp.gov.br/portal/proposicoes"


def _prop_autores() -> Dict[str, Dict[str, str]]:
    """Autor e data das ultimas 50 proposicoes (pagina oficial)."""
    out: Dict[str, Dict[str, str]] = {}
    try:
        pg = fetch_text(_PROP_URL, timeout=25)
    except Exception as e:
        print(f"[proposicoes] pagina: {e}")
        return out
    for bloco in re.split(r'<div class="prop_proposicao" data-id="', pg)[1:]:
        txt = clean_html(bloco)
        tipo = re.search(r"^\S*?\s*([A-Z][A-Z\-]{1,5})\s+-\s", txt)
        num = re.search(r"Número:\s*([\d/]+)", txt)
        aut = re.search(r"Autor:\s*(.+?)\s*\((?:Autor|Coautor)", txt)
        dat = re.search(r"Data:\s*(\d{2}/\d{2}/\d{4})", txt)
        if tipo and num:
            out[f"{tipo.group(1)}:{num.group(1)}"] = {"autor": aut.group(1).strip() if aut else "",
                                                      "data": dat.group(1) if dat else ""}
    return out


def _prop_simples(assunto: str) -> str:
    a = re.sub(r"\s+", " ", assunto or "").strip()
    a = re.sub(r"\s*e dá outras providências\.?", "", a, flags=re.I)
    a = re.sub(r"^(Indico|Indicamos) ao Excelentíssimo Senhor Prefeito Municipal,? que estude junto ao setor competente "
               r"da administração,? as possibilidades de ", "pede à Prefeitura: ", a, flags=re.I)
    a = re.sub(r"^(Requeiro|Requeremos)[^,]*,\s*", "pede: ", a, flags=re.I)
    a = re.sub(r"(?i)\s*após ouvido o (douto )?plenário e obedecidas as formalidades regimentais,?\s*", " ", a)
    a = re.sub(r"(?i)^pede:\s*o envio de ofício (à|ao)\s*", r"pede ofício \1 ", a.strip())
    return a[:260] + ("…" if len(a) > 260 else "")


_GLOSSARIO_LEIS = [
    (r"termo de colabora[çc][ãa]o|termo de fomento", "parceria em que a Prefeitura repassa dinheiro público a uma entidade "
     "(ONG, associação, APAE, asilo…) para ela prestar um serviço à população"),
    (r"conv[êe]nio", "acordo entre a Prefeitura e outro órgão ou entidade, geralmente com repasse de dinheiro"),
    (r"cr[ée]dito adicional especial", "dinheiro extra no orçamento para uma despesa que não estava prevista"),
    (r"cr[ée]dito adicional suplementar|suplementa", "reforço de dinheiro numa despesa que já existia no orçamento"),
    (r"subven[çc][ãa]o", "ajuda em dinheiro da Prefeitura para manter uma entidade"),
    (r"denomina[çc][ãa]o|d[áa] nome|denomina ", "dá nome oficial a uma rua, praça ou prédio público"),
    (r"utilidade p[úu]blica", "reconhece a entidade como de utilidade pública (ajuda a receber verbas e isenções)"),
    (r"c[óo]digo de posturas", "muda as regras de convivência e uso de espaços na cidade (barulho, calçadas, comércio)"),
    (r"doa[çc][ãa]o", "doação de bem (terreno, prédio, veículo) para ou da Prefeitura"),
    (r"desafeta", "tira a função pública de uma área para que ela possa ser vendida, doada ou cedida"),
    (r"concess[ãa]o de uso|permiss[ãa]o de uso|cess[ãa]o de uso", "empresta ou cede um bem público para alguém usar"),
    (r"plano plurianual|\bPPA\b", "plano de gastos da Prefeitura para 4 anos"),
    (r"diretrizes or[çc]ament[áa]rias|\bLDO\b", "regras para montar o orçamento do ano seguinte"),
    (r"or[çc]amento anual|\bLOA\b|estima a receita", "o orçamento: quanto a Prefeitura espera arrecadar e gastar no ano"),
    (r"t[íi]tulo de cidad[ãa]o", "homenagem: concede título de cidadão a uma pessoa"),
    (r"veto", "o Prefeito barrou uma lei aprovada; a Câmara decide se mantém ou derruba o veto"),
    (r"servidor|cargo|vencimento|reajuste", "trata de cargos, salários ou regras dos servidores públicos"),
]


def _prop_explica(assunto: str) -> str:
    """O que isso significa na pratica + aviso quando o texto oficial e vago."""
    partes = [exp for rx, exp in _GLOSSARIO_LEIS if re.search(rx, assunto or "", re.I)][:2]
    if re.search(r"(entidade|institui[çc][ãa]o|associa[çc][ãa]o) que especifica", assunto or "", re.I):
        partes.append("o resumo oficial da Câmara NÃO informa o nome da entidade nem o valor "
                      "(isso fica no texto completo do projeto/lei — vale pedir à Câmara ou ver no Diário Oficial)")
    return "; ".join(partes)


def collect_proposicoes(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    agora = now_sp()
    anos = [agora.year] + ([agora.year - 1] if agora.month == 1 else [])
    dados: List[Dict[str, Any]] = []
    for ano in anos:
        try:
            raw = fetch_text(f"https://www.cmjunqueiropolis.sp.gov.br/portal/dados-abertos/proposicoes/{ano}", timeout=30)
            dados += (json.loads(raw) or {}).get("dados", []) or []
        except Exception as e:
            print(f"[proposicoes] dados abertos {ano}: {e}")
    if not dados:
        return items
    banco = state.setdefault("proposicoes", {})
    if banco and not any(k.count(":") >= 2 for k in banco):
        banco.clear()  # formato antigo (sem assunto na chave): refaz a foto sem mandar cards
    primeira_vez = not banco
    autores = _prop_autores()
    pedidos = state.setdefault("proposicoes_pedidos", [])
    junq = cfg.get("cidades", {}).get("junqueiropolis", {})
    badge = junq.get("badge", "🟢 [JUNQUEIRÓPOLIS]")
    for d in dados:
        sigla = str(d.get("tipo", "")).split(" - ")[0].strip()
        numero = str(d.get("numero", "")).strip()
        # A Camara repete o MESMO numero para projetos diferentes (ex.: PL 010/2025 de vereador e do Executivo):
        # a chave inclui o assunto para nunca confundir um com o outro.
        assunto_chave = hashlib.sha1(norm_text(str(d.get("assunto", "")))[:120].encode()).hexdigest()[:8]
        chave = f"{sigla}:{numero}:{assunto_chave}"
        sit = str(d.get("situacao") or "").strip() or "Sem situação"
        antes = banco.get(chave)
        info_aut = autores.get(f"{sigla}:{numero}", {})
        banco[chave] = {"situacao": sit, "atualizado": d.get("dataAtualizacao", ""),
                        "autor": info_aut.get("autor") or (antes or {}).get("autor", "")}
        if primeira_vez:
            continue  # 1a vez: so guarda a foto atual (nao manda 900 cards antigos)
        autor = banco[chave]["autor"]
        assunto = _prop_simples(d.get("assunto", ""))
        data_txt = info_aut.get("data") or str(d.get("dataAtualizacao", ""))[:10]
        if re.match(r"\d{4}-\d{2}-\d{2}", data_txt):
            y, m, dd = data_txt.split("-")
            data_txt = f"{dd}/{m}/{y}"
        if sigla in _PROP_PEDIDOS:
            if antes is None:
                pedidos.append({"tipo": sigla, "numero": numero, "autor": autor, "assunto": assunto, "data": data_txt})
            continue
        if sigla not in _PROP_PROJETOS:
            continue
        decisao = re.search(r"aprovad|rejeitad|reprovad|vetad|retirad|arquivad", sit, re.I)
        if antes is None:
            evento = "NOVO PROJETO NA CÂMARA"
        elif antes.get("situacao") != sit and decisao:
            evento = f"DECISÃO: {sit.upper()}"
        else:
            continue
        cat, nomes = detect_destaque_junqueiropolis(cfg, f"{autor} {d.get('assunto', '')}")
        quem = autor or "não informado na página"
        item_id = make_id("prop", f"{chave}:{sit}")
        if item_id in state["seen_ids"]:
            continue
        linhas = [
            f"📌 O que propõe (linguagem simples): {assunto}",
            *( [f"📖 O que isso significa: {_prop_explica(d.get('assunto', ''))}"] if _prop_explica(d.get("assunto", "")) else [] ),
            f"🗂️ Tipo: {d.get('tipo', '')} | Número: {numero}",
            f"👤 Autor: {quem}",
            f"⚖️ Situação oficial: {sit}" + (f" (antes: {antes.get('situacao')})" if antes and antes.get("situacao") != sit else ""),
            "ℹ️ A Câmara não publica o voto de cada vereador (só informa se foi votado).",
        ]
        items.append({
            "id": item_id,
            "priority": 2,
            "etiqueta": f"CÂMARA — {evento}" + (f" | 👤 {', '.join(nomes)}" if nomes else ""),
            "tag_header": f"{badge} 🗳️ {evento}" + (f" — 👤 {quem}" if autor else ""),
            "titulo": f"{d.get('nome', '').strip()} — {sit}",
            "resumo": "\n".join(linhas),
            "fonte": "Câmara Municipal de Junqueirópolis — Dados Abertos de Proposições",
            "link": _PROP_URL,
            "data_dado": data_txt,
            "aviso": "Confira a proposição na página oficial (busque pelo número).",
            "prop_autor": autor,
            "prop_situacao": sit,
            "prop_assunto": assunto,
            "prop_explica": _prop_explica(d.get("assunto", "")),
        })
    del pedidos[:-400]
    if primeira_vez:
        print(f"[proposicoes] foto inicial: {len(banco)} proposicoes guardadas (sem cards)")
    return items[:6]


# ---------------------------------------------------------------------------
# INSTAGRAM DOS POLITICOS (API oficial da Meta — Business Discovery)
# Liga sozinho quando existir o secret META_TOKEN no GitHub. So le posts publicos de contas profissionais.
# ---------------------------------------------------------------------------
def _ig_handle(url: str) -> str:
    m = re.search(r"instagram\.com/([A-Za-z0-9_.]+)", url or "")
    return m.group(1).strip("/") if m else ""


_IG_STOP = set("""a o as os um uma de do da dos das em no na nos nas por para pra com sem sobre ao aos que e ou se foi vai
ser ter tem mais muito tambem isso esse essa este esta nosso nossa nossos nossas voce voces gente hoje ontem amanha dia
obrigado obrigada todos todas cada como quando onde porque pois mas ja nao sim aqui ali junto juntos sempre muito""".split())
_IG_GATILHOS = re.compile(r"(r\$|emenda|recurso|verba|inaugur|obra|licita|contrat|conv[eê]nio|asfalt|pavimen|reforma|"
                          r"constru|investi|ve[ií]culo|ambul[aâ]ncia|equipament|repasse|milh[aã]o|mil reais|projeto de lei|"
                          r"requerimento|indica[çc][ãa]o|aprovad|vota[çc][ãa]o|sess[ãa]o)", re.I)


_IG_GENERICAS = set("""camara junqueiropolis dracena projeto projetos vereador vereadora vereadores prefeitura prefeito
prefeita municipal municipio cidade sessao sessoes votacao votando votamos aprovado aprovada estivemos estamos fizemos
publico publica trabalho trabalhando populacao familia bairro bairros secretaria governo estado federal deputado
ordinaria extraordinaria oficial importante grande parceria""".split())


def _ig_palavras(t: str) -> List[str]:
    import unicodedata
    n = unicodedata.normalize("NFKD", t.lower()).encode("ascii", "ignore").decode()
    return [w for w in re.findall(r"[a-z0-9]{5,}", n) if w not in _IG_STOP and w not in _IG_GENERICAS]


def resumo_post(legenda: str) -> str:
    """Resumo SEM inventar: 1a frase + o que o post cita (valores, datas, lugares/@, #)."""
    if not legenda:
        return "Post sem legenda (só imagem/vídeo): abra o link para ver."
    frase = re.split(r"(?<=[.!?])\s", legenda.strip(), 1)[0][:220]
    cita = []
    v = re.findall(r"R\$\s*[\d\.]+(?:,\d{2})?(?:\s*(?:mil|milh[õo]es|milh[ãa]o))?", legenda, re.I)
    if v:
        cita.append("valores " + ", ".join(dict.fromkeys(v))[:120])
    d = re.findall(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b|\b\d{1,2} de (?:janeiro|fevereiro|março|abril|maio|junho|julho|agosto|setembro|outubro|novembro|dezembro)\b", legenda, re.I)
    if d:
        cita.append("datas " + ", ".join(dict.fromkeys(d))[:80])
    m = re.findall(r"@[\w\.]{3,}", legenda)
    if m:
        cita.append("marca " + ", ".join(dict.fromkeys(m))[:120])
    h = re.findall(r"#\w{3,}", legenda)
    if h:
        cita.append(" ".join(dict.fromkeys(h))[:80])
    return frase + (" | Cita: " + "; ".join(cita) if cita else "")


def pente_fino_post(legenda: str, state: Dict[str, Any], handle: str) -> List[str]:
    """Confere o que o politico disse com os documentos oficiais que o bot ja tem. Nunca acusa."""
    out: List[str] = []
    if not legenda or not _IG_GATILHOS.search(legenda):
        return ["Sem anúncio de dinheiro, obra, contrato ou votação: nada para conferir em documento oficial."]
    valores = re.findall(r"R\$\s*[\d\.]+(?:,\d{2})?", legenda)
    chave = set(_ig_palavras(legenda))
    achados = []
    for it in (state.get("queue") or {}).values():
        if str(it.get("id", "")).startswith(("ig", "alr", "igerro")):
            continue
        txt = f"{it.get('titulo', '')} {it.get('resumo', '')} {it.get('prop_assunto', '')}"
        bate_valor = any(re.sub(r"\s", "", v) in re.sub(r"\s", "", txt) for v in valores)
        comuns = chave & set(_ig_palavras(txt))
        if bate_valor or len(comuns) >= 2:
            achados.append((bate_valor, len(comuns), it, sorted(comuns)[:4]))
    achados.sort(key=lambda x: (x[0], x[1]), reverse=True)
    unicos, vistos_t = [], set()
    for a in achados:
        if a[2].get("titulo") not in vistos_t:
            vistos_t.add(a[2].get("titulo"))
            unicos.append(a)
    achados = unicos
    if achados:
        for bate, _n, it, comuns in achados[:2]:
            motivo = "mesmo valor" if bate else "mesmo assunto (" + ", ".join(comuns) + ")"
            out.append(f"✅ Bate com documento oficial — {motivo}: {it.get('titulo', '')[:110]} ({it.get('fonte', '')}) {it.get('link', '')}")
    else:
        out.append("🔎 O post anuncia algo oficial (dinheiro/obra/contrato/votação), mas não achei documento oficial "
                   "sobre isso no Diário, PNCP, Câmara ou TCE que o bot acompanha. Pode ser que ainda não saiu: vale apurar.")
    if valores and not any(a[0] for a in achados):
        out.append(f"💰 Valor citado no post ({', '.join(dict.fromkeys(valores))[:80]}) não aparece nos documentos oficiais que tenho.")
    out.append("⚠️ Não é acusação: é a conferência do que foi dito com o que está publicado oficialmente.")
    return out


def collect_instagram(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    import os
    token = (os.environ.get("META_TOKEN") or "").strip()
    conf = cfg.get("instagram_monitor", {})
    if not conf.get("ativo", True) or not token or not conf.get("ig_user_id"):
        return []  # desligado (config instagram_monitor.ativo = false) ou sem token
    agora = now_sp()
    ig_state = state.setdefault("instagram", {"vistos": [], "ultimo": "", "erro_avisado": ""})
    try:
        ultimo = datetime.fromisoformat(ig_state.get("ultimo", ""))
        if (agora - ultimo).total_seconds() < 60 * int(conf.get("intervalo_minutos", 20)):
            return []
    except Exception:
        pass
    ig_state["ultimo"] = agora.isoformat(timespec="seconds")
    vistos = set(ig_state.get("vistos", []))
    primeira_vez = not vistos
    sem_acesso = conf.get("sem_acesso", {})
    perfis = []
    for grupo in ("executivo", "vereadores"):
        for p in cfg.get("politicos_junqueiropolis", {}).get(grupo, []):
            h = _ig_handle(p.get("instagram", ""))
            if h and h not in sem_acesso:
                perfis.append((h, p))
    items: List[Dict[str, Any]] = []
    badge = cfg.get("cidades", {}).get("junqueiropolis", {}).get("badge", "🟢 [JUNQUEIRÓPOLIS]")
    versao = conf.get("versao_api", "v27.0")
    for handle, perfil in perfis:
        campos = (f"business_discovery.username({handle})"
                  "{username,name,media.limit(8){id,caption,timestamp,permalink,media_type}}")
        url = (f"https://graph.facebook.com/{versao}/{conf['ig_user_id']}?fields="
               + urllib.parse.quote(campos, safe="(){},.") + "&access_token=" + urllib.parse.quote(token))
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=20) as r:
                dados = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            corpo = e.read().decode("utf-8", errors="ignore")
            if '"code":190' in corpo or "Session has expired" in corpo or "access token" in corpo.lower():
                msg_meta = (re.search(r'"message":"(.*?)"', corpo) or [None, corpo[:160]])[1]
                print(f"[instagram] Meta recusou o token: {msg_meta[:200]}")  # a mensagem da Meta (sem o token)
                ig_state["erro_meta"] = msg_meta[:200]
                if ig_state.get("erro_avisado") != agora.strftime("%Y-%m-%d"):
                    ig_state["erro_avisado"] = agora.strftime("%Y-%m-%d")
                    items.append({
                        "id": make_id("igerro", agora.strftime("%Y-%m-%d")), "priority": 1,
                        "etiqueta": "⚠️ AVISO DO BOT — INSTAGRAM PAROU",
                        "tag_header": "⚠️ AVISO DO BOT — token do Instagram vencido ou inválido",
                        "titulo": "O monitor de posts do Instagram parou: o token da Meta venceu ou foi revogado",
                        "resumo": ("Gere um token novo no Graph API Explorer (Página JPNews) e atualize o secret META_TOKEN no GitHub.\n"
                                   f"Motivo informado pela Meta: {ig_state.get('erro_meta', '')}"),
                        "fonte": "Monitoramento JP", "link": "https://developers.facebook.com/tools/explorer/",
                        "data_dado": fmt_dt(), "aviso": "Só você vê este aviso.",
                    })
                break
            print(f"[instagram:{handle}] HTTP {e.code}: {corpo[:160]}")
            continue
        except Exception as e:
            print(f"[instagram:{handle}] Erro: {e}")
            continue
        bd = dados.get("business_discovery", {}) or {}
        for m in (bd.get("media", {}) or {}).get("data", []) or []:
            mid = str(m.get("id", ""))
            if not mid or mid in vistos:
                continue
            vistos.add(mid)
            if primeira_vez:
                continue  # 1a vez: so guarda o que ja existe (nao manda posts antigos)
            try:
                dt = datetime.strptime(m.get("timestamp", "")[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).astimezone(TZ_SP)
                data_txt = dt.strftime("%d/%m/%Y %H:%M")
            except Exception:
                continue  # sem data confiavel: nao manda
            if (agora - dt).total_seconds() > 48 * 3600:
                continue  # post antigo (ex.: fixado no perfil): so registra, nao manda
            legenda = str(m.get("caption") or "").strip()
            simples = re.sub(r"\s+", " ", legenda)
            nome = perfil.get("nome_destaque", handle)
            tipo_post = {"VIDEO": "vídeo/reel", "CAROUSEL_ALBUM": "carrossel de fotos", "IMAGE": "foto"}.get(
                str(m.get("media_type", "")), "post")
            items.append({
                "id": make_id("ig", mid),
                "priority": 3,
                "etiqueta": f"📸 INSTAGRAM — {nome}",
                "tag_header": f"{badge} 📸 POST NOVO NO INSTAGRAM — 👤 {nome}",
                "titulo": f"{nome} publicou {tipo_post} no Instagram (@{handle})",
                "resumo": (f"📝 Texto completo do post:\n{legenda or '(post sem legenda)'}\n\n"
                           f"🧾 Resumo: {resumo_post(simples)}\n\n🔍 Pente fino:\n"
                           + "\n".join(f"• {x}" for x in pente_fino_post(simples, state, handle))),
                "fonte": f"Instagram @{handle} (perfil público, lido pela API oficial da Meta)",
                "link": m.get("permalink", f"https://www.instagram.com/{handle}/"),
                "data_dado": data_txt,
                "aviso": "Confira o post antes de publicar. Declaração do político não é documento oficial.",
                "ig_handle": handle,
                "ig_legenda": simples,
            })
    ig_state["vistos"] = list(vistos)[-800:]
    if primeira_vez:
        print(f"[instagram] foto inicial: {len(vistos)} posts guardados (sem cards)")
    return items  # todos os posts novos (nada se perde)

_COVID_RE = re.compile(r"covid|coronav[ií]rus|sars-?cov|s[ií]ndrome gripal|\bsrag\b|influenza|\bgripe\b|"
                       r"boletim epidemiol[oó]gico|surto|epidemia|dengue|chikungunya|vacina[çc][ãa]o", re.I)
_DICAS_SAUDE = ("Com sintomas (febre, tosse, dor de garganta): fique em casa e procure a unidade de saúde; "
                "use máscara perto de outras pessoas; lave as mãos; mantenha a vacinação em dia "
                "(orientações gerais do Ministério da Saúde).")


def collect_saude_oficial(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """COVID/saude: noticia OFICIAL das Prefeituras de Dracena e Junqueiropolis vira card na hora (sem pesquisar).
    Na 1a vez manda so o que saiu nos ultimos 30 dias (no maximo 3)."""
    vistos = state.setdefault("saude_vistos", [])
    primeira = not vistos and not state.get("saude_iniciado")
    state["saude_iniciado"] = True
    items: List[Dict[str, Any]] = []
    for n in state.get("regiao_news", []):
        if n.get("cidade") not in ("Dracena", "Junqueirópolis"):
            continue
        texto = f"{n.get('titulo', '')} {n.get('resumo', '')}"
        if not _COVID_RE.search(texto) or n.get("link") in vistos:
            continue
        vistos.append(n.get("link"))
        info = describe_event_date(n.get("data", ""))
        if primeira and (not info.get("parsed") or info.get("days_ago", 99) > 30):
            continue
        cidade = n["cidade"]
        badge = "🟢 [JUNQUEIRÓPOLIS]" if cidade == "Junqueirópolis" else "🔵 [DRACENA]"
        items.append({
            "id": make_id("saude", n.get("link", "")),
            "priority": 2,
            "etiqueta": f"🦠 SAÚDE — OFICIAL — {cidade.upper()}",
            "tag_header": f"{badge} 🦠 SAÚDE / COVID — NOTÍCIA OFICIAL DA PREFEITURA",
            "titulo": n.get("titulo", ""),
            "resumo": (f"📝 {n.get('resumo', '')}\n\n🩺 Cuidados: {_DICAS_SAUDE}\n"
                       "📊 Números de casos por cidade: o painel oficial do SEADE só vai até 11/2025; "
                       "quando a Prefeitura publicar boletim com números, ele aparece aqui."),
            "fonte": f"Site oficial da Prefeitura de {cidade}",
            "link": n.get("link", ""),
            "data_dado": n.get("data", ""),
        })
    state["saude_vistos"] = vistos[-500:]
    return items[:3] if primeira else items


def _intensidade(mm: float) -> str:
    # classificacao da OMM por hora: fraca < 2,5 · moderada 2,5-7,6 · forte 7,6-50 · violenta > 50 mm/h
    return "violenta" if mm > 50 else "forte" if mm >= 7.6 else "moderada" if mm >= 2.5 else "fraca"


_DICAS_CHUVA = {
    "fraca": "Chuva fraca: leve guarda-chuva; atenção a pista escorregadia.",
    "moderada": "Chuva moderada: evite estacionar sob árvores; cuidado ao dirigir; recolha roupas e objetos soltos.",
    "forte": "Chuva FORTE: evite áreas que alagam, não atravesse rua alagada, fique longe de árvores e postes; "
             "Defesa Civil: 199.",
    "violenta": "Chuva MUITO FORTE: fique em local seguro, longe de árvores, postes e córregos. Defesa Civil: 199, "
                "Bombeiros: 193.",
}


def _v1(v: float) -> str:
    return f"{v:.1f}".replace(".", ",")


def collect_chuva_proximas_horas(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Previsao hora a hora das PROXIMAS 6 HORAS (Junqueiropolis e Dracena). Avisa quando vem chuva de verdade;
    manda de novo se a chuva prevista piorar. Fonte: Open-Meteo (modelo; alertas oficiais seguem vindo do INMET)."""
    items: List[Dict[str, Any]] = []
    banco = state.setdefault("chuva_horas", {})
    ordem = ["fraca", "moderada", "forte", "violenta"]
    agora = now_sp()
    for cid_key, cidade in cfg.get("cidades", {}).items():
        url = (f"https://api.open-meteo.com/v1/forecast?latitude={cidade['lat']}&longitude={cidade['lon']}"
               "&hourly=precipitation,precipitation_probability,wind_gusts_10m&forecast_hours=7"
               "&timezone=America%2FSao_Paulo")
        try:
            h = fetch_json(url, timeout=20)["hourly"]
        except Exception as e:
            print(f"[chuva6h:{cid_key}] {e}")
            continue
        horas = []
        for t, mm, pr, raj in zip(h["time"], h["precipitation"], h["precipitation_probability"], h["wind_gusts_10m"]):
            horas.append((t[11:13] + "h", float(mm or 0), int(pr or 0), float(raj or 0)))
        horas = horas[:6]
        chuvosas = [x for x in horas if x[1] >= 1.0 or (x[2] >= 70 and x[1] >= 0.3)]
        if not chuvosas:
            banco[cid_key] = {"nivel": "", "ate": ""}
            continue
        pico = max(horas, key=lambda x: x[1])
        nivel = _intensidade(pico[1])
        ant = banco.get(cid_key) or {}
        piorou = ant.get("nivel") and ordem.index(nivel) > ordem.index(ant["nivel"]) if ant.get("nivel") in ordem else True
        if not piorou and in_cooldown(state, f"chuva6h:{cid_key}", 3):
            continue
        set_cooldown(state, f"chuva6h:{cid_key}")
        banco[cid_key] = {"nivel": nivel, "ate": agora.isoformat(timespec="minutes")}
        total = sum(x[1] for x in horas)
        tabela = "\n".join(f"{'🌧️' if x[1] >= 1 else '🌦️' if x[1] > 0 else '☁️' if x[2] >= 40 else '🌤️'} {x[0]}: "
                            f"{x[2]}% de chance · {_v1(x[1])} mm" + (f" · rajada {x[3]:.0f} km/h" if x[3] >= 40 else "")
                            for x in horas)
        badge = cidade.get("badge", f"[{cidade.get('sigla', '')}]")
        items.append({
            "id": make_id("chuva6h", f"{cid_key}:{agora.strftime('%Y%m%d%H')}:{nivel}"),
            "priority": 1 if nivel in ("forte", "violenta") else 2,
            "etiqueta": f"🌧️ CHUVA NAS PRÓXIMAS HORAS — {cidade.get('sigla', '')}",
            "tag_header": f"{badge} 🌧️ CHUVA NAS PRÓXIMAS HORAS" + (" — ⚠️ FORTE" if nivel in ("forte", "violenta") else ""),
            "titulo": f"{cidade['nome']}: chuva {nivel} prevista, pico às {pico[0]} ({_v1(pico[1])} mm em 1 hora)",
            "resumo": (f"⏱️ Próximas 6 horas (atualizado às {agora.strftime('%H:%M')}):\n{tabela}\n"
                       f"💧 Total previsto: {_v1(total)} mm\n🩺 {_DICAS_CHUVA[nivel]}\n"
                       "ℹ️ Previsão de modelo meteorológico (Open-Meteo). Alertas OFICIAIS vêm do INMET/Defesa Civil "
                       "e chegam aqui separados."),
            "fonte": "Open-Meteo (previsão hora a hora)",
            "link": f"https://open-meteo.com/en/docs#latitude={cidade['lat']}&longitude={cidade['lon']}",
            "data_dado": agora.strftime("%d/%m/%Y %H:%M"),
        })
    return items


_CONCURSO_RE = re.compile(r"concurso|processo seletivo|seletivo|edital|vagas?\b|inscri[çc]|chamamento|est[aá]gio", re.I)


def collect_concursos(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """📢 Concurso / processo seletivo / edital publicado pelas Prefeituras de Junqueiropolis (prioridade) e Dracena.
    Formato padrao: titulo, quando saiu, o que diz, link. 1a vez: so os ultimos 7 dias."""
    vistos = state.setdefault("concursos_vistos", [])
    primeira = not state.get("concursos_iniciado")
    state["concursos_iniciado"] = True
    items: List[Dict[str, Any]] = []
    for n in state.get("regiao_news", []):
        cid = n.get("cidade")
        if cid not in ("Junqueirópolis", "Dracena") or n.get("link") in vistos:
            continue
        if not _CONCURSO_RE.search(f"{n.get('titulo', '')} {n.get('resumo', '')}"):
            continue
        vistos.append(n.get("link"))
        info = describe_event_date(n.get("data", ""))
        if info.get("parsed") and info.get("days_ago", 0) > 7:
            continue
        junq = cid == "Junqueirópolis"
        items.append({
            "id": make_id("conc", n.get("link", "")),
            "priority": 1 if junq else 2,
            "etiqueta": f"📢⚠️ CONCURSO / EDITAL — {cid.upper()}",
            "tag_header": f"CONCURSO / EDITAL — {'🟢 JUNQUEIRÓPOLIS' if junq else '🔵 DRACENA'}",
            "titulo": n.get("titulo", ""),
            "resumo": f"📝 {n.get('resumo', '')}\n👉 Abra o link para ver vagas, requisitos e prazo de inscrição.",
            "fonte": f"Site oficial da Prefeitura de {cid}",
            "link": n.get("link", ""),
            "data_dado": n.get("data", ""),
        })
    state["concursos_vistos"] = vistos[-500:]
    items.sort(key=lambda x: x["priority"])  # Junqueiropolis primeiro
    return items


def collect_all(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    collected: List[Dict[str, Any]] = []
    # 1) Alerta Civil SEMPRE primeiro (prioridade 1 = topo da fila)
    collected.extend(collect_alerta_civil(cfg, state))
    collected.extend(collect_diario_oficial(cfg, state))
    collected.extend(collect_gastos_prefeito_tcesp(cfg, state))
    collected.extend(collect_pncp_junqueiropolis(cfg, state))
    collected.extend(collect_leis_junqueiropolis(cfg, state))
    collected.extend(collect_viagens_junqueiropolis(cfg, state))
    collected.extend(collect_prefeito_vereadores_e_noticia_ruim(cfg, state))
    collected.extend(collect_chuva_e_vento(cfg, state))
    # 🌦️ tempo cruzado: agora vai direto em 1 mensagem curta (tempo.rodar, chamado pela agenda do main)
    collected.extend(collect_covid_alta_paulista(cfg, state))
    try:
        collected.extend(collect_proposicoes(cfg, state))
    except Exception as e:
        print(f"[proposicoes] Erro geral: {e}")
    try:  # 📸 Instagram dos politicos (so liga com o secret META_TOKEN)
        collected.extend(collect_instagram(cfg, state))
    except Exception as e:
        print(f"[instagram] Erro geral: {e}")
    try:  # 🔍 alertas "para investigar" (padroes fora do comum em dados oficiais)
        from alertas import gerar_alertas
        collected.extend(gerar_alertas(cfg, state))
    except Exception as e:
        print(f"[alertas] Erro geral: {e}")
    try:
        collect_regiao(cfg, state)  # noticias oficiais da regiao (alimenta os resumos)
        collect_imprensa_regional(cfg, state)  # imprensa regional (NAO oficial, rotulada)
    except Exception as e:
        print(f"[regiao] Erro geral: {e}")
    try:  # 📢 concursos e editais das prefeituras (Junqueiropolis primeiro)
        collected.extend(collect_concursos(cfg, state))
    except Exception as e:
        print(f"[concursos] {e}")
    try:  # 🦠 numeros de COVID / sindrome respiratoria grave por cidade (base SRAG do SUS, semanal)
        from srag import coletar as coletar_srag, noticias_covid
        collected.extend(coletar_srag(state, now_sp()))
        collected.extend(noticias_covid(state, now_sp()))
    except Exception as e:
        print(f"[srag] Erro: {e}")
    try:  # 🦠 saude/covid: noticia oficial de Dracena e Junqueiropolis vai na hora
        collected.extend(collect_saude_oficial(cfg, state))
    except Exception as e:
        print(f"[saude] Erro geral: {e}")

    # Deduplicação por conteúdo semelhante (evita duplicar mesma notícia em canais diferentes)
    known_hashes = set(state.get("content_hashes", []))
    deduped: List[Dict[str, Any]] = []
    batch_hashes = set()
    for it in collected:
        sig = content_signature(f"{it.get('titulo', '')} {it.get('resumo', '')[:120]}")
        if sig in known_hashes or sig in batch_hashes:
            continue
        it["content_hash"] = sig
        batch_hashes.add(sig)
        deduped.append(it)

    deduped.sort(key=lambda x: (int(x.get("priority", 9)), x.get("id", "")))
    return deduped
