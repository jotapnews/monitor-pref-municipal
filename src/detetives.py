"""Detetives do Vigia JP: 🕵️ Sherlock (acha a pista), 🔍 Watson (confere e contesta), 🗣️ Fofoqueiro (resume).

Regras de ouro:
- So dado oficial: Diario Oficial (PDF), TCE-SP (historico do Monitoramento JP), relatorios da Camara.
- Nunca acusa: tudo e "para investigar". Watson pode e deve dizer quando NAO ha nada estranho.
- Sempre com link oficial e PDF.
"""
import hashlib
import re
import time
import unicodedata
from collections import defaultdict
from typing import Any, Dict, List, Optional

from collectors import abs_url, fetch_text, now_sp, _diario_valores, _ler_pdf_texto

SHERLOCK, WATSON, FOFO = "🕵️ <b>Sherlock</b>", "🔍 <b>Watson</b>", "🗣️ <b>Fofoqueiro</b>"
CIDADES_PADRAO = ["junqueiropolis"]
NOMES = {"junqueiropolis": "Junqueirópolis", "dracena": "Dracena", "tupipaulista": "Tupi Paulista",
         "irapuru": "Irapuru", "adamantina": "Adamantina", "panorama": "Panorama", "pacaembu": "Pacaembu",
         "ourodoeste": "Ouro Verde", "santamercedes": "Santa Mercedes", "flora rica": "Flora Rica"}
LIMITE_ALTO = 50000.0


def _n(t: str) -> str:
    t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9 ]", "", t)


def slug_cidade(nome: str) -> str:
    return re.sub(r"\s+", "", _n(nome))


def nome_cidade(slug: str) -> str:
    return NOMES.get(slug, slug.capitalize())


def _brl(v: float) -> str:
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _esc(t: str) -> str:
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _base_empresa(emp: str) -> str:
    e = re.sub(r"\(.*?\)", "", emp or "")
    e = re.sub(r"\b(ltda|epp|me|eireli|s ?a|comercio|comercial|servicos|industria)\b", " ", _n(e))
    return re.sub(r"\s+", " ", e).strip()


# ---------------------------------------------------------------- leitura do Diario (qualquer cidade Instar)
def edicoes_recentes(slug: str, n: int = 2) -> List[str]:
    base = f"https://www.{slug}.sp.gov.br/portal/diario-oficial"
    html = fetch_text(base, timeout=20)
    nums = sorted({int(x) for x in re.findall(r"/portal/diario-oficial/ver/(\d+)", html)}, reverse=True)
    return [f"{base}/ver/{x}" for x in nums[:n]]


def ler_edicao(url: str, cache: Dict[str, Any]) -> Dict[str, Any]:
    if url in cache:
        return cache[url]
    pg = fetch_text(url, timeout=20)
    data_m = re.search(r"((?:0[1-9]|[12]\d|3[01])/(?:0[1-9]|1[0-2])/20\d{2})", pg)
    ed_m = re.search(r"Edi[çc][ãa]o\s*(?:n[º°o.]*)?\s*([\d\.\-A-Z]+)", pg)
    dl = re.search(r'href="([^"]*/portal/download/[^"]+)"', pg)
    pdf = ""
    data_pdf = ""
    valores: List[Dict[str, Any]] = []
    if dl:
        dl_url = abs_url(url, dl.group(1))
        m = re.search(r'url=([^"\'>\s]+\.pdf)', fetch_text(dl_url, timeout=20), re.I)
        pdf = abs_url(dl_url, m.group(1)) if m else dl_url
        texto = _ler_pdf_texto(pdf, max_paginas=14)
        valores = _diario_valores(texto, max_itens=15)
        meses = "janeiro|fevereiro|março|marco|abril|maio|junho|julho|agosto|setembro|outubro|novembro|dezembro"
        dm = re.search(rf"(\d{{1,2}}) de ({meses}) de (20\d{{2}})", texto[:3000], re.I)
        if dm:
            nm = [m for m in meses.split("|") if m != "marco"].index(dm.group(2).lower().replace("marco", "março")) + 1
            data_pdf = f"{int(dm.group(1)):02d}/{nm:02d}/{dm.group(3)}"
    info = {"url": url, "pdf": pdf, "data": data_pdf or (data_m.group(1) if data_m else ""), "edicao": ed_m.group(1) if ed_m else "",
            "valores": valores}
    cache[url] = info
    for k in list(cache)[:-40]:
        cache.pop(k, None)
    return info


# ---------------------------------------------------------------- Sherlock: acha pistas
def pistas_da_edicao(slug: str, ed: Dict[str, Any]) -> List[Dict[str, Any]]:
    grupos: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for v in ed["valores"]:
        if v.get("empresa"):
            grupos[_chave(v["empresa"])].append(v)
    out = []
    for base, itens in grupos.items():
        total = sum(i["valor_num"] for i in itens)
        motivos = []
        if total >= LIMITE_ALTO:
            motivos.append(f"valor alto: {_brl(total)}")
        if len(itens) >= 2:
            motivos.append(f"a mesma empresa aparece {len(itens)} vezes na mesma edição")
        if not motivos:
            continue
        uf = re.search(r"/([A-Z]{2})\)", itens[0]["empresa"])
        if uf and uf.group(1) != "SP":
            motivos.append(f"empresa de fora do estado ({uf.group(1)})")
        out.append({"id": hashlib.sha1(f"{ed['url']}|{base}".encode()).hexdigest()[:12], "tipo": "diario",
                    "cidade": slug, "empresa": itens[0]["empresa"], "base": base, "itens": itens, "total": total,
                    "motivos": motivos, "ed": ed})
    out.sort(key=lambda p: p["total"], reverse=True)
    return out


def fala_sherlock(p: Dict[str, Any]) -> str:
    ed = p["ed"]
    linhas = [f"{SHERLOCK}: Pista no Diário Oficial de {nome_cidade(p['cidade'])}"
              + (f", edição de {ed['data']}" if ed["data"] else "") + "."]
    for i in p["itens"][:4]:
        linhas.append(f"• {i['valor']} — {_esc(i['para'][:140])}" + (f" ({_esc(i['ato'])})" if i.get("ato") else ""))
    linhas.append(f"🏢 {_esc(p['empresa'])}")
    linhas.append("❓ Chamou atenção: " + "; ".join(p["motivos"]) + ".")
    if ed["pdf"]:
        linhas.append(f'📄 <a href="{_esc(ed["pdf"])}">PDF oficial</a> · 🔗 <a href="{_esc(ed["url"])}">página da edição</a>')
    return "\n".join(linhas)


# ---------------------------------------------------------------- Watson: confere
def _chave(nome: str) -> str:
    """Compara nomes ignorando espacos e 'para/p/de': 'C D SM MATERIAIS P/' == 'CD SM MATERIAIS PARA'."""
    b = re.sub(r"\b(para|p|de|da|do|e)\b", " ", _base_empresa(nome))
    return re.sub(r"\s+", "", b)[:12]


def _tce_empresa(tce: Dict[str, Any], base: str) -> Dict[str, Any]:
    chave = _chave(base)
    meses, total = [], 0.0
    for mes, d in sorted((tce or {}).items()):
        for nome, (vl, qtd, _peq) in (d.get("fornecedores") or {}).items():
            if chave and len(chave) >= 6 and _chave(nome) == chave:
                meses.append(mes)
                total += vl
                break
    return {"meses": meses, "total": total}


def fala_watson(p: Dict[str, Any], tce: Dict[str, Any], cache: Dict[str, Any]) -> Dict[str, Any]:
    h = _tce_empresa(tce, p["base"])
    explicacoes, reforcos = [], []
    meses_tce = sorted(tce or {})
    periodo = f"{meses_tce[0][5:]}/{meses_tce[0][:4]} a {meses_tce[-1][5:]}/{meses_tce[-1][:4]}" if meses_tce else ""
    if p["cidade"] == "junqueiropolis" and meses_tce:
        if len(h["meses"]) >= 3:
            explicacoes.append(f"no TCE ela é fornecedora recorrente: recebeu R$ 20 mil ou mais em {len(h['meses'])} meses "
                               f"({periodo}), somando {_brl(h['total'])}")
        elif h["meses"]:
            reforcos.append(f"no TCE só aparece com R$ 20 mil+ em {len(h['meses'])} mês(es) ({', '.join(m[5:] + '/' + m[:4] for m in h['meses'])})")
        else:
            reforcos.append(f"no TCE não aparece entre quem recebeu R$ 20 mil+ em nenhum mês de {periodo}")
    else:
        reforcos.append("ainda não tenho o histórico do TCE dessa cidade para comparar")
    if all("prorrogar" in i["para"] for i in p["itens"]):
        explicacoes.append("são prorrogações de contratos que já existiam (aditivo), não contrato novo")
    # o que o Sherlock esqueceu: a mesma empresa em OUTRAS edicoes ja lidas
    outras = []
    for url, ed in cache.items():
        if url == p["ed"]["url"]:
            continue
        for v in ed.get("valores", []):
            if v.get("empresa") and _chave(v["empresa"]) == _chave(p["base"]):
                outras.append(f"{v['valor']} na edição de {ed.get('data') or 'outra data'}")
    esqueceu = f"\n👀 O Sherlock não citou: essa empresa também aparece em outra edição — {'; '.join(outras[:3])}." if outras else ""
    if outras:
        reforcos.append("aparece em mais de uma edição")
    reais = [r for r in reforcos if "ainda não tenho" not in r]
    radar = bool(reais) or not explicacoes
    veredito = ("<b>Confere: vale olhar de perto.</b>" if radar else "<b>Contesto: não vejo nada estranho nos dados.</b>")
    txt = (f"{WATSON}: Conferi. " + veredito + "\n"
           + "".join(f"• {e[:1].upper() + e[1:]}.\n" for e in explicacoes + reforcos) + esqueceu).rstrip()
    return {"texto": txt, "radar": radar, "explicacoes": explicacoes, "reforcos": reforcos}


def fala_fofoqueiro(p: Dict[str, Any], w: Dict[str, Any]) -> str:
    emp = re.sub(r"\s*\(.*$", "", p["empresa"])
    base = f"{FOFO}: Resumindo: a {_esc(emp)} aparece com {_brl(p['total'])} no Diário de {nome_cidade(p['cidade'])}."
    if w["radar"]:
        return base + " O Sherlock estranhou e o Watson confirmou que vale olhar. <b>Fica no radar.</b> (Não é acusação.)"
    return base + " O Sherlock levantou, mas o Watson achou explicação nos dados. <b>Pode arquivar.</b>"


# ---------------------------------------------------------------- ciclo
def proxima_pista(cfg_det: Dict[str, Any], cache: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    vistos = set(cfg_det.get("vistos", []))
    for slug in cfg_det.get("cidades") or CIDADES_PADRAO:
        try:
            for url in edicoes_recentes(slug, 2):
                ed = ler_edicao(url, cache)
                for p in pistas_da_edicao(slug, ed):
                    if p["id"] not in vistos:
                        return p
        except Exception as e:
            print(f"[detetives] {slug}: {e}")
    return None


def investigar(tg: Any, chat_id: str, cfg_det: Dict[str, Any], cache: Dict[str, Any], tce: Dict[str, Any],
               pedido: bool = False, pausa: float = 3.0) -> bool:
    p = proxima_pista(cfg_det, cache)
    if not p:
        if pedido:
            cid = ", ".join(nome_cidade(c) for c in (cfg_det.get("cidades") or CIDADES_PADRAO))
            tg.send_message(chat_id, f"{SHERLOCK}: Revirei as últimas edições do Diário ({cid}). "
                                     "Nada novo fora do padrão desde a última pista. Continuo de olho.")
        return False
    cfg_det.setdefault("vistos", []).append(p["id"])
    cfg_det["vistos"] = cfg_det["vistos"][-500:]
    tg.send_message(chat_id, fala_sherlock(p))
    time.sleep(pausa)
    w = fala_watson(p, tce, cache)
    tg.send_message(chat_id, w["texto"])
    time.sleep(pausa)
    tg.send_message(chat_id, fala_fofoqueiro(p, w))
    return True


def cidades_ok(slug: str) -> bool:
    try:
        return bool(edicoes_recentes(slug, 1))
    except Exception:
        return False
