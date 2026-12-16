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
from typing import Any, Dict, List, Optional, Tuple

from collectors import abs_url, fetch_text, now_sp, _diario_valores, _ler_pdf_texto

SHERLOCK, WATSON, FOFO = "🕵️ <b>Sherlock</b>", "🔍 <b>Watson</b>", "🗣️ <b>Fofoqueiro</b>"
CIDADES_PADRAO = ["junqueiropolis"]
NOMES = {"junqueiropolis": "Junqueirópolis", "dracena": "Dracena", "tupipaulista": "Tupi Paulista",
         "irapuru": "Irapuru", "adamantina": "Adamantina", "panorama": "Panorama", "pacaembu": "Pacaembu",
         "ourodoeste": "Ouro Verde", "santamercedes": "Santa Mercedes", "flora rica": "Flora Rica"}
LIMITE_ALTO = 50000.0
DATAS: Dict[str, str] = {}  # link da edicao -> data registrada pelo Monitoramento JP (preenchido pelo vigia)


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
def edicoes_recentes(slug: str, n: int = 6) -> List[str]:
    base = f"https://www.{slug}.sp.gov.br/portal/diario-oficial"
    html = fetch_text(base, timeout=20)
    nums = sorted({int(x) for x in re.findall(r"/portal/diario-oficial/ver/(\d+)", html)}, reverse=True)
    return [f"{base}/ver/{x}" for x in nums[:n]]


_TITULO_ATO = re.compile(
    r"\b((?:DECRETO|PORTARIA|LEI(?: COMPLEMENTAR)?|TERMO|EXTRATO|EDITAL|AVISO|ATA|RESOLU[ÇC][ÃA]O|CONTRATO|"
    r"HOMOLOGA[ÇC][ÃA]O|ADJUDICA[ÇC][ÃA]O|RATIFICA[ÇC][ÃA]O|ERRATA|COMUNICADO|CONVOCA[ÇC][ÃA]O)"
    r"[A-ZÀ-Ú0-9º°\.\-/ ,]{6,110})")


def resumir_texto(texto: str) -> Dict[str, List[str]]:
    """Resumo de qualquer edicao legivel: atos publicados (titulo + do que trata) e valores com o contexto."""
    limpo = re.sub(r"[=\-_~*#•·]{3,}", " ", texto or "")
    flat = re.sub(r"\s+", " ", limpo).strip()
    atos, vistos = [], set()
    for m in _TITULO_ATO.finditer(flat):
        titulo = re.sub(r"\s+", " ", m.group(1)).strip(" ,.-")
        fim = m.end()
        if fim < len(flat) and flat[fim:fim + 1].islower():  # pegou a 1a letra da frase seguinte
            partes = titulo.rsplit(" ", 1)
            if len(partes) == 2:
                titulo, fim = partes[0], m.end() - len(partes[1])
        # Remove duplicacao no proprio cabecalho (ex.: 'Decreto Nº 8.260/2026 Decreto Nº 8.260')
        titulo = re.sub(r"^((?:DECRETO|PORTARIA|LEI|EDITAL|EXTRATO)\s+N[º°o]?\s*[\d\./]+)\s+\1", r"\1", titulo, flags=re.I)
        if len(titulo.split()) < 2 or titulo[:40] in vistos or titulo.count(". ") >= 1:
            continue
        vistos.add(titulo[:40])
        depois = flat[fim:fim + 400]
        frase = re.split(r"(?<=[a-z0-9\)])\.\s", depois, 1)[0].strip(" .:-=")
        frase = re.sub(r"[=\-_~*#•·]{3,}", " ", frase)
        frase = re.sub(r"\s+", " ", frase).strip(" .:-")
        if len(re.findall(r"[A-Za-zÀ-ú]", frase)) < 6:
            frase = ""
        atos.append(f"{titulo.title()[:90]}: {frase[:170]}" if frase else titulo.title()[:90])
        if len(atos) >= 6:
            break
    valores = []
    for mv in list(re.finditer(r"R\$\s*[\d\.]+,\d{2}", flat))[:6]:
        ctx = flat[max(0, mv.start() - 160):mv.start()]
        ctx = re.split(r"[\.;]\s", ctx)[-1].strip()
        valores.append(f"{mv.group(0)} — {ctx[-150:]}")
    return {"atos": atos, "valores": valores}


def detalhes_extrato(texto: str, ato: str) -> Dict[str, str]:
    """Do bloco do extrato no PDF: licitacao de origem, reajuste, o que foi cortado/acrescido e itens."""
    flat = re.sub(r"\s+", " ", texto or "")
    num = re.search(r"N[º°o]?\s*([\d\.]+/\d{4})", ato or "")
    if not num:
        return {}
    tipo = re.sub(r"\s*N[º°o].*$", "", re.sub(r"^Extrato D[oa]\s+", "", ato, flags=re.I)).strip()
    m = None
    for m in re.finditer(rf"{re.escape(tipo.upper())}\s*N[º°o]?\s*{re.escape(num.group(1))}", flat.upper()):
        pass
    if not m:
        return {}
    bloco = flat[m.start():m.start() + 2500]
    prox = re.search(r"EXTRATO D[OA] ", bloco[30:])
    if prox:
        bloco = bloco[:30 + prox.start()]
    out: Dict[str, str] = {}
    lic = re.search(r"(PREG[ÃA]O (?:ELETR[ÔO]NICO |PRESENCIAL )?N[º°o]?\s*[\d\./]+|CONCORR[ÊE]NCIA[^.]{0,30}?N[º°o]?\s*[\d\./]+|"
                    r"DISPENSA[^.]{0,40}?N[º°o]?\s*[\d\./]+|INEXIGIBILIDADE[^.]{0,40}?N[º°o]?\s*[\d\./]+|ATA DE REGISTRO DE PRE[ÇC]OS N[º°o]?\s*[\d\./]+)",
                    bloco, re.I)
    if lic:
        out["licitacao"] = re.sub(r"\s+", " ", lic.group(1)).strip().title().replace("Nº", "nº")
    rj = re.search(r"reajuste.{0,160}?(IPCA|IGP-?M|INPC)[^%]{0,40}?([\d]+,\d+\s*%)", bloco, re.I)
    if rj:
        out["reajuste"] = f"{rj.group(2).replace(' ', '')} pelo {rj.group(1).upper()} (inflação)"
    mud = re.search(r"((?:suprimid|acrescid)[ao]s? (?:a |as |o |os )?quantidades? de [^;]{5,120})", bloco, re.I)
    if mud:
        out["mudanca"] = re.sub(r"\s+", " ", mud.group(1)).strip(" ,.")
    itens = []
    for m_it in re.finditer(r"Item\s*\d+\s*[–-]\s*([A-ZÀ-Ú][^–]{3,140}?)\s*-?\s*[–-]?\s*Valor", bloco):
        nome_it = re.split(r",|;|\s-\s|\s\d", m_it.group(1).strip())
        desc = nome_it[0].strip()
        extra = m_it.group(1).split(",")[1].strip() if "," in m_it.group(1) and len(desc) < 22 else ""
        itens.append((desc + (f" {extra}" if extra and len(extra) < 25 else "")).strip())
    UN = {"L": "litros", "LT": "litros", "LTS": "litros", "KG": "kg", "UN": "unidades", "UND": "unidades",
          "UNID": "unidades", "TON": "toneladas", "T": "toneladas", "CX": "caixas", "PCT": "pacotes", "SC": "sacos",
          "RM": "resmas", "HORA": "horas", "HORAS": "horas", "H": "horas", "MES": "meses", "MÊS": "meses",
          "SV": "serviços", "SERV": "serviços", "M2": "m²", "M²": "m²", "M3": "m³", "M³": "m³", "M": "metros",
          "PÇ": "peças", "PC": "peças", "FR": "frascos", "GL": "galões", "DZ": "dúzias", "KIT": "kits", "CJ": "conjuntos"}
    det = []
    for m in re.finditer(r"\b\d{1,3}\s+([\d\.]+)\s+([A-ZÊ²³]{1,5})\s+([A-ZÀ-Ú][^;,(]{3,90}?)(?=\s-\s|,|;|\(|-\d|\.\s|\s{2}|$)"
                         r"(.{0,700}?)\s([\d\.]+,\d{2})\s([\d\.]+,\d{2})\s([\d\.]+,\d{2})", bloco):
        qtd, un, prod, resto, p_ant, p_novo, tot = m.groups()
        if un not in UN:
            continue
        marca = re.findall(r"\b([A-ZÀ-Ú][A-ZÀ-Ú\-]{3,})\s*$", resto.strip())
        prod = re.sub(r"\s+", " ", prod).strip(" -.").lower()
        det.append({"qtd": qtd, "un": UN[un], "produto": prod,
                    "marca": (marca[-1].title() if marca and marca[-1].lower() not in prod and marca[-1] not in
                              ("LEITE", "CAFE", "CAFÉ", "ACUCAR", "AÇÚCAR", "ARROZ", "FEIJAO", "FEIJÃO", "CARNE", "PAPEL",
                               "AGUA", "ÁGUA", "UNIDADE", "PACOTE", "CAIXA", "LITRO", "QUILO", "GRAMAS", "MINIMO", "MÍNIMO")
                              else ""),
                    "preco_antes": p_ant, "preco_novo": p_novo})
    if det:
        out["itens_det"] = det[:20]
        itens = itens or [d["produto"] for d in det]
    if not itens:
        itens = re.findall(r"\b\d[\d\.]*\s+(?:UN|UND|KG|L|TON|TONELADAS?|M3|M³|M2|M²|LITROS?|CX|PCT|SC|SACOS?)\s+"
                           r"([A-ZÀ-Ú][A-ZÀ-Ú ]{4,45})", bloco)
    limpos = []
    for i in itens:
        i = re.sub(r"\s*\([^)]*$", "", re.sub(r"\s+", " ", i)).strip(" -,.")  # tira parentese que nao fecha
        if len(i) > 45:
            i = i[:45].rsplit(" ", 1)[0]  # corta na palavra inteira
        i = re.sub(r"\s+(de|da|do|das|dos|pelo|pela|com|e|em|para|sistema)$", "", i, flags=re.I)
        if len(re.findall(r"[A-ZÀ-Úa-zà-ú]{3,}", i)) >= 1 and len(i) >= 5:
            limpos.append(i)
    itens = limpos
    if itens:
        nomes = list(dict.fromkeys(i.lower() for i in itens))
        out["itens"] = ", ".join(nomes[:4]) + (f" e mais {len(nomes) - 4} itens" if len(nomes) > 4 else "")
    ass_dt = re.search(r"Assinatura:\s*(\d{2}/\d{2}/20\d{2})", bloco, re.I)
    if ass_dt:
        out["assinatura"] = ass_dt.group(1)
    ass = re.search(r"Assinatura:\s*[\d/]+\.\s*([A-ZÀ-Ú][A-ZÀ-Ú\s]+?)\s*[-–]\s*([^.]{5,90})\.", bloco)
    if ass:
        out["setor"] = re.sub(r"\s+", " ", ass.group(2)).strip()
    return out


CACHE_VERSAO = 5  # sobe quando a leitura do PDF melhora: o que foi lido antes e refeito


def ler_edicao(url: str, cache: Dict[str, Any]) -> Dict[str, Any]:
    if url in cache and cache[url].get("v") == CACHE_VERSAO:
        return cache[url]
    pg = fetch_text(url, timeout=20)
    data_m = re.search(r"((?:0[1-9]|[12]\d|3[01])/(?:0[1-9]|1[0-2])/20\d{2})", pg)
    ed_m = re.search(r"Edi[çc][ãa]o\s*(?:n[º°o.]*)?\s*([\d\.\-A-Z]+)", pg)
    dl = re.search(r'href="([^"]*/portal/download/[^"]+)"', pg)
    pdf = ""
    data_pdf = ""
    resumo: Dict[str, List[str]] = {"atos": [], "valores": []}
    valores: List[Dict[str, Any]] = []
    if dl:
        dl_url = abs_url(url, dl.group(1))
        m = re.search(r'url=([^"\'>\s]+\.pdf)', fetch_text(dl_url, timeout=20), re.I)
        pdf = abs_url(dl_url, m.group(1)) if m else dl_url
        texto = _ler_pdf_texto(pdf, max_paginas=14)
        valores = _diario_valores(texto, max_itens=15)
        for v in valores:
            try:
                v["extrato"] = detalhes_extrato(texto, v.get("ato", ""))
            except Exception:
                v["extrato"] = {}
        resumo = resumir_texto(texto)
        meses = "janeiro|fevereiro|março|marco|abril|maio|junho|julho|agosto|setembro|outubro|novembro|dezembro"
        dm = re.search(rf"Edi[çc][ãa]o[^\n]{{0,80}}?(\d{{1,2}}) de ({meses}) de (20\d{{2}})", texto[:3000], re.I)
        if dm:
            nm = [m for m in meses.split("|") if m != "marco"].index(dm.group(2).lower().replace("marco", "março")) + 1
            data_pdf = f"{int(dm.group(1)):02d}/{nm:02d}/{dm.group(3)}"
    info = {"url": url, "pdf": pdf, "data": (DATAS.get(url, "")[:10] or data_pdf), "edicao": ed_m.group(1) if ed_m else "",
            "valores": valores, "resumo": resumo, "v": CACHE_VERSAO}
    cache[url] = info
    for k in list(cache)[:-40]:
        cache.pop(k, None)
    return info


# ---------------------------------------------------------------- Sherlock: acha pistas
def pistas_da_edicao(slug: str, ed: Dict[str, Any]) -> List[Dict[str, Any]]:
    grupos: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for v in ed["valores"]:
        if not re.search(r"[A-Za-zÀ-ú]{3}", v.get("empresa") or ""):
            v["empresa"] = ""
        if v.get("empresa"):
            grupos[_chave(v["empresa"])].append(v)
        elif v["valor_num"] >= LIMITE_ALTO:
            grupos["sem_empresa:" + v["valor"]].append(v)
    out = []
    for base, itens in grupos.items():
        por_contrato: Dict[str, Dict[str, Any]] = {}
        for i in itens:  # mesmo contrato = itens + total do aditivo: fica so o maior (o total)
            k = (re.search(r"contrato n[º°o]?\s*([\d/\.]+)", i.get("para", ""), re.I) or [None, i["valor"]])[1]
            if k not in por_contrato or i["valor_num"] > por_contrato[k]["valor_num"]:
                por_contrato[k] = i
        itens = sorted(por_contrato.values(), key=lambda x: -x["valor_num"])
        total = sum(i["valor_num"] for i in itens)
        motivos = []
        if total >= LIMITE_ALTO:
            motivos.append(f"valor alto: {_brl(total)}")
        if len(itens) >= 2 and not base.startswith("sem_empresa"):
            motivos.append(f"a mesma empresa aparece {len(itens)} vezes na mesma edição")
        if not motivos:
            continue
        uf = re.search(r"/([A-Z]{2})\)", itens[0]["empresa"])
        if uf and uf.group(1) != "SP":
            motivos.append(f"empresa de fora do estado ({uf.group(1)})")
        out.append({"id": hashlib.sha1(f"{ed['url']}|{base}".encode()).hexdigest()[:12], "tipo": "diario",
                    "cidade": slug, "empresa": itens[0]["empresa"] or "empresa não identificada no texto (veja o PDF)", "base": base, "itens": itens, "total": total,
                    "motivos": motivos, "ed": ed})
    out.sort(key=lambda p: p["total"], reverse=True)
    return out


def cidade_empresa(emp: str) -> str:
    m = re.search(r"\(([^()/]+)/([A-Z]{2})\)", emp or "")
    return f"{m.group(1).strip()}/{m.group(2)}" if m else ""


def nome_empresa(emp: str) -> str:
    return re.sub(r"\s*\([^()]*/[A-Z]{2}\)\s*$", "", emp or "").strip()


def _num_br(txt: str) -> float:
    try:
        return float(str(txt).replace(".", "").replace(",", "."))
    except Exception:
        return 0.0


def _un_sing(un: str) -> str:
    return {"litros": "litro", "toneladas": "tonelada", "kg": "kg", "caixas": "caixa", "pacotes": "pacote",
            "sacos": "saco", "resmas": "resma", "horas": "hora", "meses": "mês", "serviços": "serviço",
            "metros": "metro", "peças": "peça", "frascos": "frasco", "unidades": "unidade"}.get(un, un)


def fala_sherlock(p: Dict[str, Any]) -> str:
    ed = p["ed"]
    cid_emp = cidade_empresa(p["empresa"])
    linhas = []
    caso = p.get("caso_anterior")
    if caso:
        ult = (caso.get("ultimos") or [{}])[-1]
        linhas.append(
            f"🔄 <b>ATUALIZAÇÃO DE CASO</b> (já acompanhado {caso.get('vezes', 1)}x desde {caso.get('primeira_vez', '')}; "
            f"acumulado {_brl(caso.get('total_acumulado', 0))}"
            + (f" — última vez em {ult.get('data', '')}" if ult.get("data") else "") + ")"
        )
    linhas.append(
        f"{SHERLOCK}: Pente fino no Diário Oficial de <b>{nome_cidade(p['cidade'])}</b>"
        + (f" (edição de {ed['data']})" if ed.get("data") else "") + ":"
    )
    linhas.append(
        f"🏢 <b>Contratada:</b> {_esc(nome_empresa(p['empresa']))}"
        + (f" — sede em <b>{_esc(cid_emp)}</b>" if cid_emp else "")
    )
    prazos_resumo: List[Tuple[float, int]] = []
    nums_em = ["1️⃣", "2️⃣", "3️⃣", "4️⃣"]
    itens_p = p["itens"][:4]
    reajustes_unicos = {((i.get("extrato") or {}).get("reajuste") or "") for i in itens_p} - {""}
    setores_unicos = {((i.get("extrato") or {}).get("setor") or "") for i in itens_p} - {""}
    reajuste_comum = next(iter(reajustes_unicos)) if len(itens_p) > 1 and len(reajustes_unicos) == 1 else ""
    setor_comum = next(iter(setores_unicos)) if len(itens_p) > 1 and len(setores_unicos) == 1 else ""
    lic_vistas: set = set()
    for idx, i in enumerate(itens_p):
        ex = i.get("extrato") or {}
        m_ct = re.search(r"contrato\s+n[º°o]?\s*([\d/\.]+)", i.get("para") or "", re.I)
        cab_parts = []
        lic_atual = ex.get("licitacao") or ""
        if lic_atual and lic_atual not in lic_vistas:
            cab_parts.append(lic_atual)
            lic_vistas.add(lic_atual)
        if m_ct:
            cab_parts.append(f"Contrato nº {m_ct.group(1)}")
        elif i.get("ato"):
            cab_parts.append(i["ato"])
        prefixo = f"{nums_em[idx]} " if len(itens_p) > 1 else "📋 "
        cab_item = " · ".join(cab_parts) if cab_parts else (i.get("ato") or "Ato publicado")
        if m_ct and i.get("ato") and i["ato"] not in cab_item:
            cab_item += f" ({i['ato']})"
        linhas.append(f"\n{prefixo}<b>{_esc(cab_item)}</b>")
        if ex.get("itens_det"):
            desc_det = "; ".join(
                f"{d['qtd']} {d['un']} de {d['produto']}"
                + (f" (marca {d['marca']})" if d.get("marca") else "")
                + f" — de R$ {d['preco_antes']} para R$ {d['preco_novo']}/{_un_sing(d['un'])}"
                for d in ex["itens_det"][:2]
            )
            linhas.append(f"📦 <b>O que é:</b> {_esc(desc_det)}")
        elif ex.get("itens"):
            linhas.append(f"📦 <b>O que é:</b> {_esc(ex['itens'])}")
        data_ref = ex.get("assinatura") or ed.get("data") or ""
        prazo = _meses_ate(i.get("para") or "", data_ref) if "prorrogar" in (i.get("para") or "").lower() else None
        if prazo:
            prazos_resumo.append((float(i.get("valor_num") or 0.0), prazo))
        dt_part = f"Assinado em {ex['assinatura']} · " if ex.get("assinatura") else ""
        para_limpo = re.sub(r"\s*o\s+contrato\s+n[º°o]?\s*[\d/\.]+\s*,?\s*", " ", i.get("para") or "", flags=re.I).strip()
        prazo_txt = f" ({prazo} meses)" if prazo else ""
        linhas.append(f"📅 {dt_part}{_esc(para_limpo[:140])}{prazo_txt}")
        val_antes = 0.0
        if ex.get("itens_det"):
            soma_a = sum(_num_br(d["qtd"]) * _num_br(d["preco_antes"]) for d in ex["itens_det"])
            soma_n = sum(_num_br(d["qtd"]) * _num_br(d["preco_novo"]) for d in ex["itens_det"])
            if soma_a > 0 and soma_n > 0 and abs(soma_n - float(i.get("valor_num") or 0.0)) <= max(5.0, float(i.get("valor_num") or 0.0) * 0.03):
                val_antes = soma_a
        por_mes_txt = f" (~{_brl(float(i['valor_num']) / prazo)}/mês em {prazo} meses)" if prazo and i.get("valor_num") else ""
        if val_antes > 0:
            linhas.append(f"💰 <b>Valor anterior:</b> {_brl(val_antes)} → <b>Novo valor:</b> {i['valor']}{por_mes_txt}")
        else:
            linhas.append(f"💰 <b>Valor:</b> {i['valor']}{por_mes_txt}")
        if ex.get("reajuste") and not reajuste_comum:
            linhas.append(f"📈 <b>Reajuste:</b> {_esc(ex['reajuste'])}")
        if ex.get("mudanca"):
            linhas.append(f"✂️ <b>Mudança:</b> {_esc(ex['mudanca'])}")
        if ex.get("setor") and not setor_comum:
            linhas.append(f"🏛️ <b>Setor:</b> {_esc(ex['setor'])}")
    if reajuste_comum:
        linhas.append(f"\n📈 <b>Reajuste (todos):</b> {_esc(reajuste_comum)}")
    if setor_comum:
        linhas.append(f"🏛️ <b>Setor:</b> {_esc(setor_comum)}")
    if prazos_resumo:
        if len(prazos_resumo) == 1:
            v_tot, pr = prazos_resumo[0]
            linhas.append(
                f"\n🔎 <b>Ou seja:</b> não é um pagamento único de 1 dia — são <b>{_brl(v_tot)}</b> para <b>{pr} meses</b> "
                f"(cerca de <b>{_brl(v_tot / pr)} por mês</b>)."
            )
        else:
            pr_ref = max(pr for _, pr in prazos_resumo)
            soma_v = sum(v for v, _ in prazos_resumo)
            soma_mes = sum(v / pr for v, pr in prazos_resumo if pr > 0)
            linhas.append(
                f"\n🔎 <b>Ou seja:</b> não é gasto avulso — somando os {len(prazos_resumo)} contratos, são <b>{_brl(soma_v)}</b> "
                f"diluídos em até <b>{pr_ref} meses</b> (cerca de <b>{_brl(soma_mes)} por mês</b> no total)."
            )
    linhas.append("\n❓ <b>Chamou atenção:</b> " + "; ".join(p["motivos"]) + ".")
    if ed["pdf"]:
        linhas.append(f'📄 <a href="{_esc(ed["pdf"])}">PDF oficial</a> · 🔗 <a href="{_esc(ed["url"])}">página da edição</a>')
    return "\n".join(linhas)


def fala_resumo(p: Dict[str, Any]) -> str:
    ed, r = p["ed"], p["ed"].get("resumo") or {}
    linhas = [f"{SHERLOCK}: Li a edição do Diário Oficial de {nome_cidade(p['cidade'])}"
              + (f" de {ed['data']}" if ed["data"] else "") + ". O que tem dentro:"]
    linhas += [f"• {_esc(a)}" for a in r.get("atos", [])]
    if r.get("valores"):
        linhas.append("💰 Valores citados:")
        linhas += [f"• {_esc(v)}" for v in r["valores"]]
    linhas.append("Nada nesta edição bateu nas minhas regras de suspeita (valor alto ou empresa repetida).")
    if ed["pdf"]:
        linhas.append(f'📄 <a href="{_esc(ed["pdf"])}">PDF oficial</a> · 🔗 <a href="{_esc(ed["url"])}">página da edição</a>')
    else:
        linhas.append(f'🔗 <a href="{_esc(ed["url"])}">página da edição</a>')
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


_MESES_PT = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
             "novembro", "dezembro"]


def _meses_ate(para: str, data_ed: str) -> Optional[int]:
    """Prazo do aditivo em meses: da data da edicao ate a data 'até 31 de dezembro de 2027'."""
    m = re.search(r"até (\d{1,2}) de ([a-zç]+) de (\d{4})", para or "", re.I)
    d = re.search(r"(\d{2})/(\d{2})/(\d{4})", data_ed or "")
    if not m or not d or m.group(2).lower() not in _MESES_PT:
        return None
    fim = int(m.group(3)) * 12 + _MESES_PT.index(m.group(2).lower())
    ini = int(d.group(3)) * 12 + int(d.group(2)) - 1
    return max(1, fim - ini)


def _objeto(p: Dict[str, Any]) -> str:
    for i in p["itens"]:
        o = re.sub(r"^.*?(?:contrata[çc][ãa]o de|aquisi[çc][ãa]o de|fornecimento de|presta[çc][ãa]o de)\s+", "",
                   i.get("objeto") or "", flags=re.I)
        o = re.split(r",?\s*(?:fica|ficam|prorrogad|suprimid|acrescid)", o, 1, flags=re.I)[0].strip(" ,.;")
        if len(o) > 12:
            return o[:160]
    return ""


def quem_e(p: Dict[str, Any]) -> str:
    """🏢 Quem é a empresa e o que ela fornece/faz para a Prefeitura (tirado do extrato no PDF oficial)."""
    ex = next((i.get("extrato") for i in p["itens"] if i.get("extrato")), {}) or {}
    cid = cidade_empresa(p["empresa"])
    partes = [f"🏢 <b>Quem é:</b> {_esc(nome_empresa(p['empresa']))}" + (f", empresa de <b>{_esc(cid)}</b>" if cid else "")
              + f" — fornece para a <b>Prefeitura de {nome_cidade(p['cidade'])}</b>"]
    if ex.get("itens_det"):
        forn = "; ".join(f"{d['qtd']} {d['un']} de {d['produto']}" + (f" (marca {d['marca']})" if d.get("marca") else "")
                         + f" — de R$ {d['preco_antes']} para R$ {d['preco_novo']} por "
                         + {"litros": "litro", "toneladas": "tonelada", "kg": "kg", "caixas": "caixa", "pacotes": "pacote",
                            "sacos": "saco", "resmas": "resma", "horas": "hora", "meses": "mês", "serviços": "serviço",
                            "metros": "metro", "peças": "peça", "frascos": "frasco"}.get(d["un"], "unidade")
                         for d in ex["itens_det"][:3])
        partes.append(f"📦 <b>O que fornece:</b> {_esc(forn)}")
    elif ex.get("itens"):
        partes.append(f"📦 <b>O que fornece:</b> {_esc(ex['itens'])}")
    else:
        obj = _objeto(p)
        partes.append(f"📦 <b>Para quê:</b> {_esc(obj)}" if obj else "📦 O extrato não detalha o produto: veja o PDF.")
    if ex.get("setor"):
        partes.append(f"🏛️ <b>Para qual setor:</b> {_esc(ex['setor'])}")
    return "\n".join(partes)


def fala_watson(p: Dict[str, Any], tce: Dict[str, Any], cache: Dict[str, Any]) -> Dict[str, Any]:
    """Confere e EXPLICA com numeros (nao basta dizer 'achei explicacao')."""
    h = _tce_empresa(tce, p["base"])
    explicacoes, reforcos, conferir = [], [], []
    meses_tce = sorted(tce or {})
    periodo = f"{meses_tce[0][5:]}/{meses_tce[0][:4]} a {meses_tce[-1][5:]}/{meses_tce[-1][:4]}" if meses_tce else ""
    detalhes: Dict[str, Any] = {"objeto": _objeto(p)}
    aditivo = all("prorrogar" in i["para"] for i in p["itens"])
    if aditivo:
        nums = sorted({re.search(r"nº ([\d/\.]+)", i["para"]).group(1) for i in p["itens"] if re.search(r"nº ([\d/\.]+)", i["para"])})
        explicacoes.append(f"não é contrato novo: é renovação (aditivo) do{'s' if len(nums) > 1 else ''} contrato{'s' if len(nums) > 1 else ''} "
                           f"nº {', '.join(nums)}, que já existia{'m' if len(nums) > 1 else ''}")
        if any("reduzir" in i["para"] for i in p["itens"]):
            explicacoes.append("o aditivo ainda REDUZ quantidades em relação ao contrato original")
    prazo = _meses_ate(p["itens"][0]["para"], p["ed"].get("data", "")) if aditivo else None
    if p["cidade"] == "junqueiropolis" and meses_tce:
        if h["meses"]:
            media = h["total"] / len(h["meses"])
            detalhes.update(meses=len(h["meses"]), total=h["total"], media=media)
            ult = h["meses"][-1]
            txt_hist = (f"no TCE ela já recebeu da Prefeitura {_brl(h['total'])} em {len(h['meses'])} meses ({periodo}), "
                        f"média de {_brl(media)} nesses meses; o último foi {ult[5:]}/{ult[:4]}")
            if prazo:
                por_mes = p["total"] / prazo
                detalhes.update(prazo=prazo, por_mes=por_mes)
                ritmo = por_mes / media if media else 99
                comp = (f"o aditivo dá cerca de {_brl(por_mes)} por mês em {prazo} meses, "
                        + ("parecido com o que ela já recebe" if 0.5 <= ritmo <= 1.5 else
                           f"{ritmo:.1f} vezes o que ela costuma receber por mês" if ritmo > 1.5 else
                           "abaixo do que ela costuma receber por mês"))
                (explicacoes if ritmo <= 1.5 else reforcos).append(comp)
            (explicacoes if len(h["meses"]) >= 3 else reforcos).append(txt_hist)
        else:
            reforcos.append(f"no TCE ela NÃO aparece entre quem recebeu R$ 20 mil+ em nenhum mês de {periodo}: "
                            "valor alto para quem não tinha histórico grande")
    else:
        reforcos.append("ainda não tenho o histórico do TCE dessa cidade para comparar")
    if "não identificada" not in p["empresa"]:
        try:  # listas oficiais de empresas punidas (CEIS / CNEP, Portal da Transparencia)
            from emendas import empresa_punida
            pun = empresa_punida(re.sub(r"\s*\(.*$", "", p["empresa"]))
            if pun:
                reforcos.insert(0, "🚨 a empresa CONSTA na lista oficial de punidas: " + "; ".join(pun[:2]))
            elif pun == []:
                explicacoes.append("não consta nas listas oficiais de empresas punidas (CEIS e CNEP)")
        except Exception as e:
            print(f"[detetives] ceis: {e}")
    outras = []
    for url, ed in cache.items():
        if url == p["ed"]["url"]:
            continue
        for v in ed.get("valores", []):
            if v.get("empresa") and _chave(v["empresa"]) == _chave(p["base"]):
                outras.append(f"{v['valor']} na edição de {ed.get('data') or 'outra data'}")
    esqueceu = f"\n👀 O Sherlock não citou: essa empresa também aparece em outra edição — {'; '.join(outras[:3])}." if outras else ""
    if outras:
        reforcos.append("aparece em mais de uma edição do Diário")
    caso = p.get("caso_anterior")
    if caso:
        reforcos.append(
            f"caso reincidente: já investigamos esta empresa {caso.get('vezes', 1)}x desde {caso.get('primeira_vez', '')} "
            f"(total acumulado {_brl(caso.get('total_acumulado', 0))})"
        )
    ex = next((i.get("extrato") for i in p["itens"] if i.get("extrato")), {}) or {}
    detalhes["extrato"] = ex
    if ex.get("licitacao"):
        explicacoes.insert(0, "contrato originado de licitação oficial (citada acima)")
    else:
        conferir.append("se houve licitação no começo (o extrato não cita o número)")
    if ex.get("reajuste"):
        explicacoes.append("reajuste dentro do índice oficial de inflação")
    if aditivo:
        conferir.append("se os preços do aditivo são os mesmos do contrato original (está no PDF)")
    reais = [r for r in reforcos if "ainda não tenho" not in r]
    radar = bool(reais) or not explicacoes
    sem_dados = not reais and not explicacoes
    veredito = ("<b>Não consigo confirmar nem contestar</b> com os dados que tenho." if sem_dados else
                "<b>Confere: vale olhar de perto.</b>" if radar else "<b>Contesto: não vejo nada estranho nos dados.</b>")
    linhas = [f"{WATSON}: Conferi. {veredito}"]
    if explicacoes:
        linhas.append("✅ <b>O que explica:</b>")
        linhas += [f"• {e[:1].upper() + e[1:]}." for e in explicacoes]
    if reais:
        linhas.append("⚠️ <b>O que chama atenção:</b>")
        linhas += [f"• {r[:1].upper() + r[1:]}." for r in reais]
    elif reforcos:
        linhas += [f"• {r[:1].upper() + r[1:]}." for r in reforcos]
    txt = "\n".join(linhas) + esqueceu
    return {"texto": txt, "radar": radar, "sem_dados": sem_dados, "explicacoes": explicacoes, "reforcos": reais,
            "conferir": conferir, "detalhes": detalhes}


def fala_fofoqueiro(p: Dict[str, Any], w: Dict[str, Any]) -> str:
    d = w.get("detalhes", {}) or {}
    ex = d.get("extrato") or {}
    emp = re.sub(r"\s*(?:\(| – | - ).*$", "", p["empresa"]).title() if "não identificada" not in p["empresa"] else "Uma empresa sem nome no texto"
    o_que = ex.get("itens") or d.get("objeto") or ""
    cid_emp = cidade_empresa(p["empresa"])
    emp_txt = _esc(nome_empresa(p["empresa"]).title()) if "não identificada" not in p["empresa"] else "uma empresa (nome não identificado)"
    renov = any("prorrogar" in i["para"] for i in p["itens"])
    frases = [f"a <b>Prefeitura de {nome_cidade(p['cidade'])}</b> "
              + ((f"renovou por mais {d['prazo']} meses" if d.get("prazo") else "renovou") if renov else "fechou")
              + f" o contrato" + (f" de {_esc(o_que)}" if o_que else "") + f" com {emp_txt}"
              + (f" (empresa de {_esc(cid_emp)})" if cid_emp else "") + f", até {_brl(p['total'])}."]
    if d.get("media") and d.get("por_mes"):
        frases.append(f"Por mês dá {_brl(d['por_mes'])}; ela costuma receber {_brl(d['media'])} nos meses de pagamento grande.")
    if w.get("sem_dados"):
        fecho = "<b>Pista em aberto</b>: ainda não dá para conferir com dados."
    elif w["radar"]:
        fecho = "<b>Fica no radar</b>: " + "; ".join(w["reforcos"] or ["não achei explicação nos dados"]) + "."
    else:
        fecho = "<b>Pode arquivar.</b>"
    linhas = [f"{FOFO}: Resumindo: " + " ".join(frases), fecho]
    if d.get("meses"):
        linhas.append(f"💡 Curiosidade: nos dados do TCE, ela teve {d['meses']} meses com pagamento de R$ 20 mil+, "
                      f"somando {_brl(d['total'])}.")
    if w.get("conferir"):
        linhas.append("🔎 Para ir além: " + " e ".join(w["conferir"]) + ".")
    linhas.append("<i>Não é acusação: é o que os dados oficiais mostram.</i>")
    return "\n".join(linhas)


# ---------------------------------------------------------------- ciclo (ranking + memoria de casos)
def pontuar_pista(p: Dict[str, Any], casos: Dict[str, Any]) -> float:
    """Nota de relevancia para priorizar a pista mais quente (em vez de pegar so a primeira)."""
    nota = min(p.get("total", 0.0) / 10000.0, 50.0)
    motivos_txt = " ".join(p.get("motivos") or []).lower()
    if "fora do estado" in motivos_txt:
        nota += 15.0
    if "mesma edição" in motivos_txt:
        nota += 12.0
    ex = next((i.get("extrato") for i in p.get("itens", []) if i.get("extrato")), {}) or {}
    lic = (ex.get("licitacao") or "").lower()
    if "dispensa" in lic or "inexigibilidade" in lic:
        nota += 20.0
    elif not lic:
        nota += 6.0
    if any("prorrogar" in (i.get("para") or "").lower() for i in p.get("itens", [])):
        nota += 8.0
    ch = _chave(p.get("base", ""))
    if ch and ch in (casos or {}):
        nota += 25.0  # novidade em caso ja acompanhado sobe para o topo
    return nota


def registrar_caso(cfg_det: Dict[str, Any], p: Dict[str, Any]) -> None:
    """Guarda memoria de empresas/contratos investigados para conectar novidades futuras."""
    if p.get("tipo") != "diario" or "não identificada" in (p.get("empresa") or ""):
        return
    ch = _chave(p.get("base", ""))
    if not ch or len(ch) < 4:
        return
    casos = cfg_det.setdefault("casos", {})
    data_ev = (p.get("ed") or {}).get("data") or now_sp().strftime("%d/%m/%Y")
    url_ev = (p.get("ed") or {}).get("url") or ""
    reg = casos.get(ch)
    if not reg:
        reg = {
            "empresa": nome_empresa(p.get("empresa", "")),
            "primeira_vez": data_ev,
            "vezes": 0,
            "total_acumulado": 0.0,
            "ultimos": [],
        }
        casos[ch] = reg
    if any(u.get("url") == url_ev for u in reg.get("ultimos", [])):
        return
    reg["vezes"] = int(reg.get("vezes", 0)) + 1
    reg["total_acumulado"] = float(reg.get("total_acumulado", 0.0)) + float(p.get("total", 0.0))
    reg["ultimos"] = (reg.get("ultimos") or [])[-4:] + [{
        "data": data_ev,
        "cidade": p.get("cidade", ""),
        "valor": float(p.get("total", 0.0)),
        "url": url_ev,
    }]
    if len(casos) > 200:
        for k in list(casos.keys())[:-200]:
            casos.pop(k, None)


def resumo_casos(cfg_det: Dict[str, Any]) -> str:
    """Lista os casos recentes em acompanhamento na memoria dos Detetives."""
    casos = cfg_det.get("casos") or {}
    if not casos:
        return "📂 Ainda não há casos salvos na memória. Conforme os Detetives investigam, eles passam a acompanhar cada empresa."
    ordenados = sorted(casos.values(), key=lambda c: (c.get("vezes", 0), c.get("total_acumulado", 0.0)), reverse=True)
    linhas = [f"📂 <b>Casos em acompanhamento ({len(casos)} empresas):</b>"]
    for c in ordenados[:10]:
        linhas.append(
            f"• <b>{_esc(c.get('empresa', '')[:50])}</b> — {c.get('vezes', 1)}x desde {c.get('primeira_vez', '')} "
            f"(soma {_brl(c.get('total_acumulado', 0.0))})"
        )
    linhas.append("\n<i>Sempre que uma dessas empresas voltar a aparecer no Diário Oficial, o Sherlock conecta o caso automaticamente.</i>")
    return "\n".join(linhas)


def proxima_pista(cfg_det: Dict[str, Any], cache: Dict[str, Any], n_edicoes: int = 6) -> Optional[Dict[str, Any]]:
    """Varre todas as edicoes recentes (dia todo + ultimos dias), rankeia por relevancia e conecta casos anteriores."""
    vistos = set(cfg_det.get("vistos", []))
    casos = cfg_det.get("casos") or {}
    candidatas: List[Dict[str, Any]] = []
    resumos: List[Dict[str, Any]] = []
    for slug in cfg_det.get("cidades") or CIDADES_PADRAO:
        try:
            for url in edicoes_recentes(slug, n_edicoes):
                ed = ler_edicao(url, cache)
                pistas = pistas_da_edicao(slug, ed)
                for p in pistas:
                    if p["id"] not in vistos:
                        ch = _chave(p.get("base", ""))
                        caso = casos.get(ch) if ch else None
                        if caso and not any(u.get("url") == ed["url"] for u in caso.get("ultimos", [])):
                            p["caso_anterior"] = caso
                        p["_score"] = pontuar_pista(p, casos)
                        candidatas.append(p)
                rid = "res_" + hashlib.sha1(url.encode()).hexdigest()[:12]
                r = ed.get("resumo") or {}
                if not pistas and rid not in vistos and (r.get("atos") or r.get("valores")):
                    resumos.append({"id": rid, "tipo": "resumo", "cidade": slug, "ed": ed})
        except Exception as e:
            print(f"[detetives] {slug}: {e}")
    if candidatas:
        candidatas.sort(key=lambda x: (x.get("_score", 0.0), x.get("total", 0.0)), reverse=True)
        return candidatas[0]
    if resumos:
        return resumos[0]
    return None


def _ha_dias(data_str: str) -> str:
    """'14/12/2026' -> '14/12/2026 (há 2 dias)' ou '16/12/2026 (hoje)'."""
    m = re.search(r"(\d{2})/(\d{2})/(20\d{2})", data_str or "")
    if not m:
        return data_str or ""
    try:
        from datetime import date
        d = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        hoje = now_sp().date()
        diff = (hoje - d).days
        if diff <= 0:
            suf = "hoje"
        elif diff == 1:
            suf = "ontem — há 1 dia"
        else:
            suf = f"há {diff} dias"
        return f"{m.group(0)} ({suf})"
    except Exception:
        return m.group(0)


def ficha_completa(p: Dict[str, Any], tce: Dict[str, Any], cache: Dict[str, Any]) -> str:
    """Ficha única compacta (Sherlock + Watson + Veredito): sem omitir nenhum dado, sem parede de 3 mensagens."""
    ed = p["ed"]
    w = fala_watson(p, tce, cache)
    d = w.get("detalhes", {}) or {}
    cid_emp = cidade_empresa(p["empresa"])
    data_pub = _ha_dias(ed.get("data") or "")
    cab_data = f" | Publicado {data_pub}" if data_pub else ""

    linhas: List[str] = []
    caso = p.get("caso_anterior")
    if caso:
        ult = (caso.get("ultimos") or [{}])[-1]
        linhas.append(
            f"🔄 <b>ATUALIZAÇÃO DE CASO</b> ({caso.get('vezes', 1)}x desde {caso.get('primeira_vez', '')} · "
            f"soma {_brl(caso.get('total_acumulado', 0))}"
            + (f" · últ. {ult.get('data', '')}" if ult.get("data") else "") + ")"
        )
    linhas.append(f"🕵️ <b>SHERLOCK · {nome_cidade(p['cidade'])}</b>{cab_data}")
    linhas.append(
        f"🏢 <b>{_esc(nome_empresa(p['empresa']))}</b>" + (f" ({_esc(cid_emp)})" if cid_emp else "")
    )

    itens_p = p["itens"][:4]
    reajustes_u = {((i.get("extrato") or {}).get("reajuste") or "") for i in itens_p} - {""}
    setores_u = {((i.get("extrato") or {}).get("setor") or "") for i in itens_p} - {""}
    reaj_comum = next(iter(reajustes_u)) if len(reajustes_u) == 1 else ""
    setor_comum = next(iter(setores_u)) if len(setores_u) == 1 else ""

    # Contexto em 1 frase direta para ninguém ficar boiando
    renov = any("prorrogar" in (i.get("para") or "").lower() for i in itens_p)
    n_ct = len(itens_p)
    acao_ctx = (f"renovou (aditivo) {n_ct} contratos já existentes" if n_ct > 1 else "renovou (aditivo) um contrato já existente") if renov else (
        f"publicou {n_ct} contratos/pagamentos" if n_ct > 1 else "fechou um contrato/pagamento"
    )
    setor_ctx = f" para a área de {setor_comum}" if setor_comum else ""
    reaj_ctx = f", com reajuste de {reaj_comum}" if reaj_comum else ""
    linhas.append(
        f"📌 <b>O que aconteceu:</b> a Prefeitura de {nome_cidade(p['cidade'])} {acao_ctx} com essa empresa{setor_ctx}{reaj_ctx}."
    )

    prazos_resumo: List[Tuple[float, int]] = []
    nums_em = ["1️⃣", "2️⃣", "3️⃣", "4️⃣"]
    lic_vistas: set = set()
    for idx, i in enumerate(itens_p):
        ex = i.get("extrato") or {}
        m_ct = re.search(r"contrato\s+n[º°o]?\s*([\d/\.]+)", i.get("para") or "", re.I)
        cab_parts = []
        lic_atual = ex.get("licitacao") or ""
        if lic_atual and lic_atual not in lic_vistas:
            cab_parts.append(lic_atual)
            lic_vistas.add(lic_atual)
        if m_ct:
            cab_parts.append(f"Contrato {m_ct.group(1)}")
        prefixo = f"{nums_em[idx]} " if len(itens_p) > 1 else "📋 "
        cab_item = " · ".join(cab_parts) if cab_parts else (i.get("ato") or "Ato publicado")
        linhas.append(f"\n{prefixo}<b>{_esc(cab_item)}</b>")

        if ex.get("itens_det"):
            for itd in ex["itens_det"]:
                linhas.append(
                    f"• 📦 {_esc(itd['qtd'])} {_esc(itd['un'])} de {_esc(itd['produto'])}"
                    + (f" ({_esc(itd['marca'])})" if itd.get("marca") else "")
                    + f" — R$ {itd['preco_antes']} → R$ {itd['preco_novo']}/{_un_sing(itd['un'])}"
                )
        elif ex.get("itens"):
            linhas.append(f"• 📦 {_esc(ex['itens'])}")

        data_ref = ex.get("assinatura") or ed.get("data") or ""
        prazo = _meses_ate(i.get("para") or "", data_ref) if "prorrogar" in (i.get("para") or "").lower() else None
        if prazo:
            prazos_resumo.append((float(i.get("valor_num") or 0.0), prazo))
        para_limpo = re.sub(r"\s*o\s+contrato\s+n[º°o]?\s*[\d/\.]+\s*,?\s*", " ", i.get("para") or "", flags=re.I).strip()
        dt_ass = f"Assinado {_ha_dias(ex['assinatura'])} · " if ex.get("assinatura") else ""
        linhas.append(f"• 📅 {dt_ass}{_esc(para_limpo[:110])}" + (f" ({prazo} meses)" if prazo else ""))

        val_antes = 0.0
        if ex.get("itens_det"):
            soma_a = sum(_num_br(itd["qtd"]) * _num_br(itd["preco_antes"]) for itd in ex["itens_det"])
            soma_n = sum(_num_br(itd["qtd"]) * _num_br(itd["preco_novo"]) for itd in ex["itens_det"])
            if soma_a > 0 and soma_n > 0 and abs(soma_n - float(i.get("valor_num") or 0.0)) <= max(5.0, float(i.get("valor_num") or 0.0) * 0.03):
                val_antes = soma_a
        por_mes_txt = f" (~{_brl(float(i['valor_num']) / prazo)}/mês)" if prazo and i.get("valor_num") else ""
        if val_antes > 0:
            linhas.append(f"• 💰 {_brl(val_antes)} → <b>{i['valor']}</b>{por_mes_txt}")
        else:
            linhas.append(f"• 💰 <b>{i['valor']}</b>{por_mes_txt}")
        if ex.get("reajuste") and not reaj_comum:
            linhas.append(f"• 📈 {_esc(ex['reajuste'])}")
        if ex.get("mudanca"):
            linhas.append(f"• ✂️ {_esc(ex['mudanca'])}")
        if ex.get("setor") and not setor_comum:
            linhas.append(f"• 🏛️ {_esc(ex['setor'])}")

    if prazos_resumo:
        soma_v = sum(v for v, _ in prazos_resumo)
        pr_ref = max(pr for _, pr in prazos_resumo)
        soma_mes = sum(v / pr for v, pr in prazos_resumo if pr > 0)
        linhas.append(
            f"\n🔎 <b>Na prática:</b> não é gasto de 1 dia — são <b>{_brl(soma_v)}</b> diluídos em <b>{pr_ref} meses</b> "
            f"(~<b>{_brl(soma_mes)}/mês</b>)."
        )

    # Conferência compacta do Watson (TCE + CEIS + outras edições)
    watson_pts: List[str] = []
    for r_item in w.get("reforcos") or []:
        watson_pts.append(r_item)
    if d.get("meses"):
        watson_pts.append(f"TCE: {_brl(d['total'])} em {d['meses']} meses (média {_brl(d['media'])}/mês)")
    if not any("CEIS" in x or "punidas" in x for x in watson_pts):
        if any("CEIS" in x for x in (w.get("explicacoes") or [])):
            watson_pts.append("sem punição no CEIS/CNEP")
    if watson_pts:
        linhas.append("🔍 <b>Watson:</b> " + " · ".join(watson_pts[:3]) + ".")

    if w.get("sem_dados"):
        veredito = "🟡 <b>Pista em aberto</b> (sem dados suficientes para cruzar)"
    elif w["radar"]:
        veredito = "⚠️ <b>Fica no radar</b> — vale olhar de perto"
    else:
        veredito = "✅ <b>Nada estranho nos dados</b> (pode arquivar)"
    linhas.append(f"🗣️ <b>Veredito:</b> {veredito}.")

    links_p = []
    if ed.get("pdf"):
        links_p.append(f'📄 <a href="{_esc(ed["pdf"])}">PDF oficial</a>')
    links_p.append(f'🔗 <a href="{_esc(ed["url"])}">Página da edição</a>')
    linhas.append(" · ".join(links_p) + "\n<i>Dados oficiais — não é acusação.</i>")
    return "\n".join(linhas)


def investigar(tg: Any, chat_id: str, cfg_det: Dict[str, Any], cache: Dict[str, Any], tce: Dict[str, Any],
               pedido: bool = False, pausa: float = 3.0, novidades_oficiais: Optional[List[Dict[str, Any]]] = None) -> bool:
    p = proxima_pista(cfg_det, cache)
    if not p:
        # Se pediu manualmente e nao ha mais edicoes novas do Diario, mostra a publicacao oficial mais recente nao vista
        if pedido and novidades_oficiais:
            vistos = set(cfg_det.get("vistos", []))
            for it in novidades_oficiais:
                iid = "pub_" + hashlib.sha1(str(it.get("id") or it.get("link") or it.get("titulo")).encode()).hexdigest()[:12]
                if iid in vistos:
                    continue
                cfg_det.setdefault("vistos", []).append(iid)
                cfg_det["vistos"] = cfg_det["vistos"][-800:]
                tit = _esc(str(it.get("titulo") or "")[:180])
                res = _esc(str(it.get("resumo") or "")[:500])
                fnt = _esc(str(it.get("fonte") or "Fonte oficial"))
                lnk = str(it.get("link") or "")
                dt_d = _esc(_ha_dias(str(it.get("data_dado") or "")))
                msg = (
                    f"{SHERLOCK}: No Diário Oficial já te mostrei tudo o que saiu até agora. "
                    f"Mas encontrei esta publicação recente para você acompanhar:\n\n"
                    f"📰 <b>{tit}</b>\n"
                    + (f"{res}\n" if res else "")
                    + f"\n<i>🏛️ {fnt}" + (f" · {dt_d}" if dt_d else "") + "</i>"
                    + (f'\n🔗 <a href="{_esc(lnk)}">Abrir publicação oficial</a>' if lnk else "")
                )
                tg.send_message(chat_id, msg)
                return True
        if pedido:
            cid = ", ".join(nome_cidade(c) for c in (cfg_det.get("cidades") or CIDADES_PADRAO))
            tg.send_message(chat_id, f"{SHERLOCK}: Revirei todas as edições recentes do Diário ({cid}) e as publicações oficiais. "
                                     "Você já está 100% em dia — nada novo desde a última checagem. Continuo de olho.")
        return False
    cfg_det.setdefault("vistos", []).append(p["id"])
    cfg_det["vistos"] = cfg_det["vistos"][-800:]
    if p["tipo"] == "resumo":
        tg.send_message(chat_id, fala_resumo(p))
        return True
    tg.send_message(chat_id, ficha_completa(p, tce, cache))
    registrar_caso(cfg_det, p)
    return True


def cidades_ok(slug: str) -> bool:
    try:
        return bool(edicoes_recentes(slug, 1))
    except Exception:
        return False
