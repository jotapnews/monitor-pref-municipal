"""Vigia JP: segundo bot (token VIGIA_TOKEN). Dois botoes: 🔍 Verificar e 👀 Vigiar.

- Cada grupo tem a SUA lista de vigias (estado por chat). Grupo novo so opera depois que o Jeff fala nele.
- Procura so nas fontes que o Monitoramento JP ja coleta (Diario, prefeituras, Camara, PNCP, INMET, imprensa regional),
  lidas de state/state.json. Nunca inventa: sem fonte, diz que nao achou (e que isso nao prova que e mentira).
"""
import argparse
import hashlib
import os
import re
import subprocess
import sys
import time
import unicodedata
import urllib.parse
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from collectors import clean_html, fetch_text, now_sp
from storage import load_json, save_json
from telegram_api import TelegramClient
import detetives as dt

DET_PEDIDOS: List[str] = []  # chats que tocaram em 'Investigar agora'

OWNER_ID = 551453458
STOP = set("""a o as os um uma uns umas de do da dos das em no na nos nas por para pra com sem sobre ao aos que e eh ou
se foi vai vao ser ter tem teve tera esta estao era sao mais muito tambem isso isto esse essa esses essas verdade
mentira certeza real sera ha havera quando onde como qual quais quem entao ja nao sim
quero saber alguma algum coisa coisas hoje ontem agora recente recentes ultimo ultima ultimos ultimas
verifica verificar procura procurar busca buscar olha olhar mostra mostrar fala falar diz dizer
aconteceu acontecendo saiu saindo existe estou voce vc bot vigia favor aqui ali la tudo nada site link noticia noticias
novo nova novos novas me dizia manda mandar ve ver pesquisa pesquisar""".split())
CIDADES = ["junqueiropolis", "dracena", "tupi paulista", "irapuru", "adamantina", "panorama", "pacaembu", "ouro verde",
           "santa mercedes", "nova guataporanga", "paulicéia", "paulicea", "presidente prudente", "lucelia", "flora rica"]

def acoes_resultado(ch: Dict[str, Any], frase: str) -> Dict[str, Any]:
    """Botoes embaixo da resposta: vigiar o mesmo assunto com 1 toque, ou verificar outra coisa."""
    h = hashlib.sha1(frase.encode("utf-8")).hexdigest()[:8]
    ult = ch.setdefault("ultimos", {})
    ult[h] = frase[:200]
    for k in list(ult)[:-20]:
        ult.pop(k, None)
    return {"inline_keyboard": [[{"text": "⏱ 24h", "callback_data": f"v:jn:{h}:24"},
                                 {"text": "⏱ 48h", "callback_data": f"v:jn:{h}:48"},
                                 {"text": "⏱ 7 dias", "callback_data": f"v:jn:{h}:168"}],
                                [{"text": "👀 Vigiar esse assunto", "callback_data": f"v:vg:{h}"},
                                 {"text": "🔍 Verificar outra", "callback_data": "v:verificar"}],
                                [{"text": "📋 Meus vigias", "callback_data": "v:lista"}]]}


MENU = {"inline_keyboard": [[{"text": "🔍 Verificar", "callback_data": "v:verificar"},
                             {"text": "👀 Vigiar", "callback_data": "v:vigiar"}],
                            [{"text": "📋 O que estou vigiando", "callback_data": "v:lista"},
                             {"text": "🕵️ Detetives", "callback_data": "v:dt:menu"}]]}

def det_menu(det: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    d = det or {}
    ligado = d.get("ligado", True)
    lim = int(d.get("limite_dia") or 8)
    lbl_on = "⏸️ Pausar Diário/Detetives" if ligado else "▶️ Despausar Diário/Detetives"
    return {"inline_keyboard": [
        [{"text": "🕵️ Investigar agora", "callback_data": "v:dt:agora"}],
        [{"text": lbl_on, "callback_data": "v:dt:onoff"}],
        [{"text": f"🎚️ Limitador: {lim}/dia", "callback_data": "v:dt:limite"},
         {"text": "📂 Casos", "callback_data": "v:dt:casos"}],
        [{"text": "🏙️ Cidades investigadas", "callback_data": "v:dt:cid"}],
    ]}


DET_MENU = det_menu()


def norm(t: str) -> str:
    t = unicodedata.normalize("NFD", str(t).lower())
    return re.sub(r"[^a-z0-9 ]+", " ", "".join(c for c in t if unicodedata.category(c) != "Mn"))


def palavras(frase: str) -> List[str]:
    return [w for w in norm(frase).split() if len(w) >= 3 and w not in STOP]


def esc(t: str) -> str:
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def limpar_link(url: str) -> str:
    """Tira utm_*, fbclid etc. do endereco."""
    try:
        p = urllib.parse.urlsplit(url)
        q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query)
             if not re.match(r"(utm_|fbclid|gclid|igshid|mc_|ref$|si$)", k.lower())]
        return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, urllib.parse.urlencode(q), ""))
    except Exception:
        return url


# ---------------------------------------------------------------- fontes
def carregar_fontes(path_state: str, cfg: Dict[str, Any]) -> List[Dict[str, str]]:
    """Itens que o Monitoramento JP ja coletou: [{texto, titulo, link, fonte, oficial, data, id}]"""
    s = load_json(path_state, {}) or {}
    out: List[Dict[str, str]] = []
    for it in (s.get("queue") or {}).values():
        out.append({"id": it.get("id", ""), "titulo": it.get("titulo", ""), "link": it.get("link", ""),
                    "fonte": it.get("fonte", "Fonte oficial"), "oficial": "1",
                    "data": it.get("data_dado") or it.get("created_at", ""),
                    "texto": norm(f"{it.get('titulo','')} {it.get('resumo','')} {it.get('prop_assunto','')} "
                                  f"{it.get('fonte','')}")})
    for n in s.get("regiao_news") or []:
        out.append({"id": n.get("link", ""), "titulo": n.get("titulo", ""), "link": n.get("link", ""),
                    "fonte": f"Site da Prefeitura de {n.get('cidade','')}", "oficial": "1", "data": n.get("data", ""),
                    "texto": norm(f"{n.get('titulo','')} {n.get('resumo','')} {n.get('cidade','')}")})
    for n in s.get("imprensa_news") or []:
        out.append({"id": n.get("link", ""), "titulo": n.get("titulo", ""), "link": n.get("link", ""),
                    "fonte": n.get("fonte", "Imprensa regional"), "oficial": "",
                    "data": n.get("data", ""), "texto": norm(f"{n.get('titulo','')} {n.get('resumo','')}")})
    return out


GENERICAS = {"prefeitura", "municipal", "municipio", "cidade", "camara", "noticia", "noticias", "nova", "novo", "novas",
             "novos", "publicou", "saiu", "sobre", "oficial", "diario"}


def casa(termo_palavras: List[str], texto: str) -> bool:
    """TODAS as palavras do assunto precisam aparecer (menos as genericas, tipo 'prefeitura').
    Nome de cidade tambem precisa aparecer. Sem 'achismo': na duvida, nao casa."""
    if not termo_palavras:
        return False
    nucleo = [w for w in termo_palavras if w not in GENERICAS] or termo_palavras
    return all(re.search(rf"\b{re.escape(w)}", texto) for w in nucleo)


def _dias(data: str) -> Optional[int]:
    m = re.search(r"(\d{2})/(\d{2})/(\d{4})", data or "") or re.search(r"(\d{4})-(\d{2})-(\d{2})", data or "")
    if not m:
        return None
    try:
        g = m.groups()
        d = datetime(int(g[0]), int(g[1]), int(g[2])) if len(g[0]) == 4 else datetime(int(g[2]), int(g[1]), int(g[0]))
        return (now_sp().replace(tzinfo=None) - d).days
    except Exception:
        return None


def _data_txt(data: str) -> str:
    n = _dias(data)
    if n is None:
        return ""
    return f"{data.split(' ')[0]} (hoje)" if n <= 0 else f"{data.split(' ')[0]} (há {n} dia{'s' if n != 1 else ''})"


# ---------------------------------------------------------------- busca ao vivo + recencia
def _dt(data: str) -> Optional[datetime]:
    m = re.search(r"(\d{2})/(\d{2})/(\d{4})(?:\D+(\d{1,2})h?(\d{2})?)?", data or "")
    if m:
        d, mo, y, h, mi = m.groups()
        return datetime(int(y), int(mo), int(d), int(h or 12), int(mi or 0))
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})(?:\D+(\d{2}):(\d{2}))?", data or "")
    if m:
        y, mo, d, h, mi = m.groups()
        return datetime(int(y), int(mo), int(d), int(h or 12), int(mi or 0))
    return None


def idade_txt(dt: Optional[datetime]) -> str:
    if not dt:
        return ""
    seg = (now_sp().replace(tzinfo=None) - dt).total_seconds()
    if seg < 0:
        return dt.strftime("%d/%m %Hh%M")
    if seg < 3600:
        return f"há {max(1, int(seg // 60))} min"
    if seg < 86400:
        return f"há {int(seg // 3600)} h"
    return f"há {int(seg // 86400)} dia(s) ({dt.strftime('%d/%m')})"


def noticias_ao_vivo(termo: str, horas: int = 48) -> List[Dict[str, str]]:
    """Busca de noticias NA HORA (Google Noticias, so como buscador: mostra o jornal de origem e o horario)."""
    from email.utils import parsedate_to_datetime
    pal = palavras(termo)
    if not pal:
        return []
    dias = max(1, -(-horas // 24))
    q = urllib.parse.quote_plus(f"{' '.join(pal)} when:{dias}d")
    url = f"https://news.google.com/rss/search?q={q}&hl=pt-BR&gl=BR&ceid=BR:pt-419"
    out: List[Dict[str, str]] = []
    try:
        xml_txt = fetch_text(url, timeout=20)
    except Exception as e:
        print(f"[vigia] busca ao vivo falhou: {e}")
        return out
    agora = now_sp().replace(tzinfo=None)
    nucleo = [w for w in pal if w not in GENERICAS] or pal
    for bloco in re.findall(r"<item>.*?</item>", xml_txt, re.S)[:40]:
        def tag(n: str) -> str:
            m = re.search(rf"<{n}[^>]*>(.*?)</{n}>", bloco, re.S)
            return re.sub(r"^<!\[CDATA\[|\]\]>$", "", m.group(1).strip()) if m else ""
        try:
            dt = parsedate_to_datetime(tag("pubDate")).astimezone(now_sp().tzinfo).replace(tzinfo=None)
        except Exception:
            continue
        if (agora - dt).total_seconds() > horas * 3600:
            continue
        titulo = re.sub(r"\s+", " ", clean_html(tag("title"))).strip()
        fonte = (re.search(r"<source[^>]*>(.*?)</source>", bloco, re.S) or [None, "Imprensa"])[1]
        titulo = re.sub(rf"\s+-\s+{re.escape(fonte)}$", "", titulo)
        if not all(re.search(rf"\b{re.escape(w)}", norm(titulo)) for w in nucleo):
            continue  # so o que realmente fala do assunto
        link = tag("link")
        out.append({"id": link, "titulo": titulo, "link": link, "fonte": fonte, "oficial": "",
                    "data": dt.strftime("%d/%m/%Y %Hh%M"), "texto": norm(titulo), "dt": dt.isoformat()})
    return out


def _juntar_bruto(frase: str, fontes: List[Dict[str, str]], horas: int, ao_vivo: bool = True) -> List[Dict[str, str]]:
    pal = palavras(frase)
    agora = now_sp().replace(tzinfo=None)
    lim = agora - timedelta(hours=horas)
    achados = []
    for f in fontes:
        if not casa(pal, f["texto"]):
            continue
        dt = _dt(f["data"])
        if dt is None or dt < lim - timedelta(hours=12) or dt > agora + timedelta(days=2):
            continue  # data de dia inteiro: folga de meio dia; futuro so alerta vigente
        achados.append(dict(f, dt=dt.isoformat()))
    if ao_vivo:
        vistos = {a["link"] for a in achados}
        achados += [n for n in noticias_ao_vivo(frase, horas) if n["link"] not in vistos]
    achados.sort(key=lambda f: f["dt"], reverse=True)  # mais recentes primeiro
    return achados


def eh_junq(frase: str) -> bool:
    t = norm(frase)
    return bool(politico_do_termo(frase)) or any(w in t for w in ("junqueiropolis", "camara", "vereador", "emenda"))


def _nome_completo(p: Dict[str, Any]) -> str:
    nd = p.get("nome_destaque", "")
    curto = re.sub(r"\s*\(.*$", "", nd)
    if len(palavras(curto)) >= 2:
        return curto
    m = re.search(r"\((.*?)\)", nd)
    return m.group(1) if m else curto


def juntar(frase: str, fontes: List[Dict[str, str]], horas: int, ao_vivo: bool = True) -> List[Dict[str, str]]:
    """Se o assunto e um politico de Junqueiropolis: so entra o que e COMPROVADAMENTE sobre ele
    (documento oficial de Junqueiropolis que cita o nome, ou texto com nome completo + Junqueiropolis)."""
    p = politico_do_termo(frase)
    if not p:
        return _juntar_bruto(frase, fontes, horas, ao_vivo)
    nome = _nome_completo(p)
    apelidos = [norm(a).strip() for a in [nome] + list(p.get("aliases") or [])
                if len(palavras(a)) >= 2]
    brutos = _juntar_bruto(nome, fontes, horas, ao_vivo=False)
    if ao_vivo:
        vistos = {b["link"] for b in brutos}
        brutos += [n for n in noticias_ao_vivo(nome + " Junqueirópolis", horas) if n["link"] not in vistos]
    ok = []
    for f in brutos:
        cita_nome = any(a and a in f["texto"] for a in apelidos)
        de_junq = "junqueiropolis" in f["texto"] or "junqueiropolis" in norm(f.get("fonte", "") + " " + f.get("link", ""))
        if cita_nome and de_junq:
            ok.append(f)
    ok.sort(key=lambda f: f["dt"], reverse=True)
    return ok


# ---------------------------------------------------------------- verificar
def _ln(link: str) -> str:
    """Link curto e clicavel: noticia de busca vira 'Abrir notícia'; site oficial mostra o endereco."""
    l = limpar_link(link)
    if "news.google.com" in l:
        return f'<a href="{esc(l)}">Abrir notícia</a>'
    return esc(l)


def verificar(frase: str, fontes: List[Dict[str, str]], horas: int = 48) -> str:
    frase = frase.strip()
    if re.match(r"https?://", frase):
        sp = urllib.parse.urlsplit(frase)
        if "news.google.com" in sp.netloc.lower():
            q_val = urllib.parse.parse_qs(sp.query).get("q", [""])[0]
            q_val = re.sub(r"\bwhen:\S+", "", q_val).strip()
            if q_val:
                return verificar(q_val, fontes, horas)
        if "instagram.com" in sp.netloc.lower() and re.search(r"instagram\.com/([A-Za-z0-9_.]+)", frase, re.I):
            desde = now_sp().replace(tzinfo=None) - timedelta(hours=horas)
            rot = "24 horas" if horas <= 24 else "48 horas" if horas <= 48 else f"{horas // 24} dias"
            return ultimos_do_link(frase, desde, rot)
        # Qualquer outro link/site: mostra segurança do domínio + últimas publicações reais (ou resumo da matéria)
        base_seg = verificar_link(frase)
        desde = now_sp().replace(tzinfo=None) - timedelta(days=30 if horas <= 48 else max(7, horas // 24))
        rot = "últimos 30 dias" if horas <= 48 else f"últimos {horas // 24} dias"
        if eh_materia("", frase):
            exp = explicar(frase)
            return base_seg + (f"\n\n{exp}" if exp else "")
        ult = ultimos_do_link(frase, desde, rot)
        if "nenhuma publicação nova" not in ult.lower():
            return base_seg + "\n\n" + ult
        exp = explicar(frase)
        return base_seg + (f"\n\n{exp}" if exp else "\n\n" + ult)
    pal = palavras(frase)
    if not pal:
        return "Não entendi o que verificar. Escreva uma frase, por exemplo: <i>concurso na prefeitura de Dracena</i>."
    achados = juntar(frase, fontes, horas)
    if eh_junq(frase):  # Junqueiropolis / politicos: oficial primeiro; imprensa so se cita Junqueiropolis
        achados = ([f for f in achados if f["oficial"]] +
                   [f for f in achados if not f["oficial"] and "junqueiropolis" in f["texto"]])
    oficiais = [f for f in achados if f["oficial"]]
    fontes_dist = {f["fonte"] for f in achados}
    agora = now_sp().strftime("%d/%m às %Hh%M")
    janela = "24 horas" if horas <= 24 else "48 horas" if horas <= 48 else f"{horas // 24} dias"
    cab = f"<b>🔎 {agora} — {'últimas' if horas <= 48 else 'últimos'} {janela}:</b> <i>{esc(frase)}</i>\n\n"
    if not achados:
        return (cab + f"❌ <b>Nada {'nas últimas' if horas <= 48 else 'nos últimos'} {janela}</b> "
                "(Diário, prefeituras, Câmara, PNCP, INMET e notícias).\n"
                "Isso <b>não prova que é mentira</b>. " + ("Tente ⏱ 7 dias ou t" if horas <= 48 else "T")
                + "oque em 👀 Vigiar para eu avisar quando sair.")
    if oficiais:
        nota = f"✅ <b>{len(achados)} resultado(s), com fonte oficial.</b>"
    elif len(fontes_dist) >= 2:
        nota = f"🟡 <b>{len(achados)} resultado(s) em {len(fontes_dist)} veículos, sem fonte oficial.</b> Confie com cuidado."
    else:
        nota = "🟠 <b>Só um veículo falou.</b> Não dá para confirmar."
    linhas = []
    for f in achados[:8]:
        marca = "🏛️" if f["oficial"] else "📰"
        ida = idade_txt(datetime.fromisoformat(f["dt"]))
        linhas.append(f"{marca} <b>{esc(f['fonte'])}</b> · {ida}\n{esc(f['titulo'][:170])}\n{_ln(f['link'])}")
    return cab + nota + "\n\n" + "\n\n".join(linhas) + (f"\n\n<i>+{len(achados) - 8} mais antigos.</i>" if len(achados) > 8 else "")


def verificar_link(url: str) -> str:
    limpo = limpar_link(url)
    host = urllib.parse.urlsplit(limpo).netloc.lower()
    host_sem = host[4:] if host.startswith("www.") else host
    oficial = host_sem.endswith(".gov.br") or host_sem.endswith(".sp.gov.br") or host_sem.endswith(".leg.br")
    encurtador = host_sem in {"bit.ly", "tinyurl.com", "t.co", "goo.gl", "is.gd", "cutt.ly", "rb.gy", "wa.me"}
    t = [f"<b>Link analisado:</b> {esc(limpo)}", f"Endereço verdadeiro do site: <b>{esc(host_sem)}</b>"]
    if oficial:
        t.append("✅ Domínio de governo (.gov.br). Mesmo assim confira se o endereço é exatamente o do órgão.")
    elif encurtador:
        t.append("🟠 Link encurtado: esconde o destino. Não dá para saber onde leva. Cuidado.")
    else:
        t.append("🟡 Não é domínio oficial de governo. Não consigo dizer se é golpe; desconfie se pedir senha, CPF, "
                 "pagamento ou dados do cartão.")
    if limpo != url:
        t.append("🧹 Tirei o rastreamento do endereço (utm etc.).")
    return "\n".join(t)


# ---------------------------------------------------------------- vigias
def sig_pagina(url: str) -> str:
    return hashlib.sha1(re.sub(r"\s+", " ", clean_html(fetch_text(url, timeout=20))).encode("utf-8")).hexdigest()


def _chave_url(u: str) -> str:
    """A mesma materia tem o mesmo numero no endereco, mesmo que o titulo mude."""
    sp = urllib.parse.urlsplit(u)
    if re.search(r"/20\d{2}/\d{2}/", sp.path):  # post de blog: o numero e o ANO, nao identifica a materia
        return sp.netloc + sp.path.rstrip("/")
    m = re.search(r"/(\d{3,})(?:/|$|\?)", u)
    return (sp.netloc + ":" + m.group(1)) if m else u.split("#")[0].rstrip("/")


def eh_materia(titulo: str, url: str) -> bool:
    """So materia/documento/post de verdade, nunca botao de menu ('Ver mais') nem pagina fixa de transparencia."""
    if re.search(r"ver mais|clique para|saiba mais|leia mais|acessar$", titulo, re.I):
        return False
    if re.search(r"/turismo/|/galeria|/fotos|/banner|/transparencia/|/servicos/|/secretarias/|/internautas/|/ouvidoria|/contato|/institucional|/privacidade|/newsletter|/busca/|/login|/cadastro", url, re.I):
        return False  # paginas fixas de menu/transparencia/banners nao sao materias novas
    if url in _DATAS_FEED or "news.google.com" in url.lower():
        return True  # item vindo de feed RSS/Atom ou Google Noticias e sempre materia real
    if re.search(r"\.pdf($|\?)", url, re.I):
        return True
    sp = urllib.parse.urlsplit(url)
    # post de blog (Blogger: /2026/12/titulo.html · WordPress: /2026/12/14/titulo/)
    if re.search(r"/20\d{2}/\d{2}/(\d{2}/)?[\w%-]{6,}(\.html?|/)?$", sp.path, re.I):
        return True
    tipo = re.search(r"noticia|diario|licita|edital|concurso|publica|decreto|portaria|lei|comunicado|aviso|processo|materia|artigo|post|ghtml", url, re.I)
    if re.search(r"/\d{3,}(?:/|$|\?)", url) and (tipo or re.search(r"\d{2}/\d{2}/\d{4}", titulo)):
        return True
    # Qualquer outro site de noticias/blog (mesmo sem .gov.br ou numero): precisa ter caminho de materia + titulo real
    if not sp.netloc.lower().endswith(".gov.br") and len(sp.path.strip("/")) >= 12 and len((titulo or "").strip()) >= 25:
        return True
    return False


_MESES_EXT = {"janeiro": 1, "fevereiro": 2, "marco": 3, "março": 3, "abril": 4, "maio": 5, "junho": 6,
              "julho": 7, "agosto": 8, "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12}


def _data_do_item(titulo: str, url: str) -> Optional[datetime]:
    """Extrai data/hora de publicacao do feed, do texto do link (varios formatos Instar/Diario) ou do endereco."""
    dt_i = _DATAS_FEED.get(url)
    if dt_i:
        return dt_i
    t = titulo or ""
    m = re.search(r"(\d{2})/(\d{2})/(20\d{2})(?:\s*(?:[àa]s|-)?\s*(\d{1,2})[h:](\d{2}))?", t, re.I)
    if m:
        try:
            return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), int(m.group(4) or 0), int(m.group(5) or 0))
        except ValueError:
            pass
    m = re.search(r"\b(\d{1,2})\s+(JAN|FEV|MAR|ABR|MAI|JUN|JUL|AGO|SET|OUT|NOV|DEZ)\s+(20\d{2})(?:\s*[-–]\s*(\d{1,2})[h:](\d{2}))?", t, re.I)
    if m and m.group(2).upper() in _MESES_ABR:
        try:
            return datetime(int(m.group(3)), _MESES_ABR[m.group(2).upper()], int(m.group(1)), int(m.group(4) or 0), int(m.group(5) or 0))
        except ValueError:
            pass
    m = re.search(r"\b(\d{1,2})\s+de\s+([a-zç]+)\s+de\s+(20\d{2})\b", t, re.I)
    if m and m.group(2).lower() in _MESES_EXT:
        try:
            return datetime(int(m.group(3)), _MESES_EXT[m.group(2).lower()], int(m.group(1)))
        except ValueError:
            pass
    m = re.search(r"\b(JAN|FEV|MAR|ABR|MAI|JUN|JUL|AGO|SET|OUT|NOV|DEZ)\s+(\d{2})\b", t)
    if m and m.group(1) in _MESES_ABR:
        agora = now_sp().replace(tzinfo=None)
        ano = agora.year
        try:
            cand = datetime(ano, _MESES_ABR[m.group(1)], int(m.group(2)))
            if cand > agora + timedelta(days=7):
                cand = datetime(ano - 1, _MESES_ABR[m.group(1)], int(m.group(2)))
            return cand
        except ValueError:
            pass
    m = re.search(r"/(20\d{2})/(\d{2})/(?:(\d{2})/)?", urllib.parse.urlsplit(url).path)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3) or 1))
        except ValueError:
            pass
    hp = hora_publicacao(url)
    if hp:
        m = re.search(r"(\d{2})/(\d{2})/(20\d{2})(?:\s*[àa]s\s*(\d{1,2})h(\d{2}))?", hp, re.I)
        if m:
            try:
                return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), int(m.group(4) or 0), int(m.group(5) or 0))
            except ValueError:
                pass
    return None


def partes_titulo(t: str) -> Tuple[str, str, str]:
    """'TITULO 14/12/2026 Cultura A Prefeitura...' -> ('Titulo', '14/12/2026', 'Cultura')."""
    t = re.sub(r"\s+\d+ visualiza[çc][õo]es.*$", "", t).strip()
    t = re.sub(r"^H[áa]\s+\d+\s+(?:dias?|horas?|minutos?)\s+", "", t, flags=re.I)
    t = re.sub(r"^\d{1,2}\s+(?:JAN|FEV|MAR|ABR|MAI|JUN|JUL|AGO|SET|OUT|NOV|DEZ)\s+20\d{2}(?:\s*[-–]\s*\d{1,2}[h:]\d{2})?\s+", "", t, flags=re.I)
    t = re.sub(r"^(?:JAN|FEV|MAR|ABR|MAI|JUN|JUL|AGO|SET|OUT|NOV|DEZ)\s+\d{2}\s+", "", t)
    t = re.sub(r"\s+Ler online\s+Baixar\s+Postagem:.*$", "", t, flags=re.I).strip()
    t = re.sub(r"^Edi[çc][ãa]o\s+extra\s+Edi[çc][ãa]o\s+", "Edição extra ", t, flags=re.I)
    m_ext = re.search(r"\s+\d{1,2}\s+de\s+[a-zç]+\s+de\s+20\d{2}.*$", t, re.I)
    if m_ext:
        t = t[:m_ext.start()].strip()
    m = re.search(r"\s(\d{2}/\d{2}/\d{4})\s*(.*)$", t)
    titulo = t[:m.start()].strip() if m else t
    if titulo.isupper():
        titulo = titulo.capitalize()
        titulo = re.sub(r"\b(dracena|junqueirópolis|junqueiropolis|são paulo|tupi paulista|adamantina|irapuru|"
                        r"panorama|pacaembu|natal|sp|undime|tce|sus|covid-19|covid)\b",
                        lambda m: m.group(1).upper() if len(m.group(1)) <= 5 and m.group(1) not in ("natal",) else m.group(1).title(),
                        titulo)
    return titulo[:160], (m.group(1) if m else ""), (m.group(2).split(" ")[0] if m else "")


_MESES_ABR = {"JAN": 1, "FEV": 2, "MAR": 3, "ABR": 4, "MAI": 5, "JUN": 6, "JUL": 7, "AGO": 8, "SET": 9, "OUT": 10,
              "NOV": 11, "DEZ": 12}
_LISTA_CACHE: Dict[str, str] = {}


def hora_publicacao(url: str) -> str:
    """'14/12/2026 às 15h20' pela lista de noticias do site (o bloco da PROPRIA materia, nunca o vizinho)."""
    m = re.search(r"(https?://[^/]+)/portal/noticias/\d+/\d+/(\d+)/", url)
    if not m:
        return ""
    base, nid = m.groups()
    if base not in _LISTA_CACHE:
        try:
            _LISTA_CACHE[base] = fetch_text(base + "/portal/noticias", timeout=20)
        except Exception:
            _LISTA_CACHE[base] = ""
    h = _LISTA_CACHE[base]
    i = h.find(f"/{nid}/")
    if i < 0:
        return ""
    prox = [x.start() for x in re.finditer(r"/portal/noticias/\d+/\d+/(\d+)/", h[i + 10:]) if x.group(1) != nid]
    seg = h[i:i + 10 + (prox[0] if prox else 3000)]
    d = re.search(r"(\d{2}) ([A-Z]{3}) (\d{4})(?: - (\d{1,2})h(\d{2}))?", seg)
    if not d or d.group(2) not in _MESES_ABR:
        return ""
    txt = f"{d.group(1)}/{_MESES_ABR[d.group(2)]:02d}/{d.group(3)}"
    return txt + (f" às {d.group(4)}h{d.group(5)}" if d.group(4) else "")


_DIARIO_RESUMO_CACHE: Dict[str, Any] = {}


def _resumo_diario(url: str) -> Tuple[str, str]:
    """Le o PDF de uma edicao do Diario Oficial e devolve resumo com TEMAS/ATOS e VALORES (se houver)."""
    try:
        ed = dt.ler_edicao(url, _DIARIO_RESUMO_CACHE)
    except Exception as e:
        print(f"[vigia] erro lendo diario {url}: {e}")
        return "", ""
    linhas: List[str] = []
    atos = (ed.get("resumo") or {}).get("atos") or []
    if atos:
        linhas.append("📋 Temas: " + " | ".join(a[:130] for a in atos[:3]))
    vals_estrut = ed.get("valores") or []
    vals_brutos = (ed.get("resumo") or {}).get("valores") or []
    if vals_estrut:
        itens_v = []
        for v in vals_estrut[:3]:
            emp = dt.nome_empresa(v.get("empresa") or "")
            para = (v.get("para") or "")[:75]
            det = f"{emp} — {para}" if emp and para else (emp or para)
            itens_v.append(f"{v.get('valor', '')}" + (f" ({det})" if det else ""))
        linhas.append("💰 Valores: " + "; ".join(itens_v))
    elif vals_brutos:
        linhas.append("💰 Valores: " + "; ".join(v[:110] for v in vals_brutos[:3]))
    if not linhas:
        linhas.append("📄 Edição publicada em PDF (sem texto selecionável — abra o link para ver).")
    return "\n".join(linhas)[:620], ed.get("data", "")


def resumo_materia(url: str, limite: int = 420) -> Tuple[str, str]:
    """(o que a materia diz, data e hora). Explica com as primeiras frases do texto da propria materia."""
    if re.search(r"/portal/diario-oficial/ver/\d+", url, re.I):
        return _resumo_diario(url)
    try:
        h = fetch_text(url, timeout=15)
    except Exception:
        return "", ""
    h = re.sub(r"<(script|style|noscript)\b.*?</\1>", " ", h, flags=re.S | re.I)
    partes = []
    corpo = re.search(r'class="ntc_cont_descricao_noticia[^"]*"[^>]*>(.*?)</div>\s*</div>', h, re.S)
    if corpo:
        partes.append(clean_html(re.sub(r"<br\s*/?>", " ", corpo.group(1))))
    if not partes and re.search(r"/20\d{2}/\d{2}/", url):  # post de blog: comeco do texto do proprio post
        m = re.search(r'class=["\'][^"\']*\b(?:post-body|entry-content|post-content|article-body)\b[^"\']*["\'][^>]*>(.*)',
                      h, re.S | re.I)
        if m:
            corpo_post = re.sub(r"\s+", " ", clean_html(re.sub(r"<br\s*/?>", " ", m.group(1)[:20000]))).strip()
            if len(corpo_post) >= 40:
                partes.append(corpo_post)
    if not partes:
        for p in re.findall(r"<p[^>]*>(.*?)</p>", h, re.S | re.I):
            p = re.sub(r"\s+", " ", clean_html(p)).strip()
            if len(p) >= 80:
                partes.append(p)
                break
    if not partes:
        m = re.search(r'<meta[^>]+(?:name|property)="(?:og:)?description"[^>]+content="([^"]{60,})"', h, re.I)
        if m:
            partes.append(m.group(1))
    txt = re.sub(r"\s+", " ", " ".join(partes)).strip()
    if len(txt) > limite:
        corte = txt[:limite]
        fim = max(corte.rfind(". "), corte.rfind("! "))
        txt = corte[:fim + 1] if fim > 150 else corte.rsplit(" ", 1)[0] + "…"
    quando = hora_publicacao(url)
    if not quando:
        d = re.search(r'ntc_data_noticia[^>]*>\s*(\d{2}) ([A-Z]{3}) (\d{4})', h)
        if d and d.group(2) in _MESES_ABR:
            quando = f"{d.group(1)}/{_MESES_ABR[d.group(2)]:02d}/{d.group(3)}"
    return txt, quando


_IMG_CACHE: Dict[str, str] = {}


def imagem_materia(url: str) -> str:
    """Foto de capa da materia (a mesma que aparece no card do site): og:image, twitter:image ou 1a foto grande."""
    if url in _IMG_CACHE:
        return _IMG_CACHE[url]
    img = ""
    try:
        h = fetch_text(url, timeout=15)
        for pat in (r'<meta[^>]+(?:property|name)=["\'](?:og:image(?::secure_url)?|twitter:image(?::src)?)["\'][^>]+content=["\']([^"\']+)',
                    r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\']',
                    r'<link[^>]+rel=["\']image_src["\'][^>]+href=["\']([^"\']+)'):
            m = re.search(pat, h, re.I)
            if m:
                img = m.group(1)
                break
        if not img:  # sem capa declarada: primeira foto do texto que nao seja icone/logo/rede social
            for src in re.findall(r'<img[^>]+src=["\']([^"\']+)', h, re.I):
                if not re.search(r"logo|icon|avatar|sprite|pixel|blank|emoji|facebook|instagram|twitter|whatsapp|youtube|social|rede|share|compartilh|btn|button|menu|header|footer|rodape|topo|brasao|bandeira|acessib|vlibras|seta|arrow|\.svg|\.gif", src, re.I):
                    img = src
                    break
        img = urllib.parse.urljoin(url, img.replace("&amp;", "&").strip()) if img else ""
        if img and not img.startswith("http"):
            img = ""
    except Exception:
        img = ""
    _IMG_CACHE[url] = img
    return img


def enviar_com_foto(tg: TelegramClient, chat_id: str, texto: str, link: str) -> bool:
    """Se a materia tem foto, manda FOTO + legenda (igual ao card do site). Senao, ou se o Telegram
    recusar a imagem, manda so o texto. Devolve True se foi com foto."""
    img = imagem_materia(link) if link else ""
    if img and len(texto) <= 1024:
        r = tg.send_photo(chat_id, img, texto)
        if r.get("ok"):
            return True
        print(f"[vigia] foto recusada ({img}): {r.get('description', '')[:120]}")
    tg.send_message(chat_id, texto, preview_url=link or None)  # sem foto: previa grande do site em cima
    return False


_CONCURSO = re.compile(r"concurso|processo seletivo|seletivo|edital|vagas?\b|inscri[çc]|chamamento|est[aá]gio", re.I)


def _feed_da_pagina(url: str, html: str) -> str:
    """Blog (Blogger/WordPress) monta a lista de posts por JavaScript: o feed tem os posts de verdade."""
    sp = urllib.parse.urlsplit(url)
    base = f"{sp.scheme}://{sp.netloc}"
    m = re.match(r"/search/label/([^/?#]+)", sp.path)
    if m and "blogger" in html.lower():
        return f"{base}/feeds/posts/default/-/{m.group(1)}?alt=rss&max-results=25"
    if "wp-content" in html and sp.path.strip("/"):
        return url.split("?")[0].rstrip("/") + "/feed/"
    if not sp.path.strip("/"):  # pagina inicial: feed do site todo
        f = re.search(r'<link[^>]+type=["\']application/rss\+xml["\'][^>]+href=["\']([^"\']+)', html, re.I)
        if f:
            return urllib.parse.urljoin(url, f.group(1))
    return ""


_DATAS_FEED: Dict[str, datetime] = {}  # link do post -> data de publicacao (do feed)


def _links_do_feed(feed: str) -> Dict[str, str]:
    from email.utils import parsedate_to_datetime
    out: Dict[str, str] = {}
    try:
        x = fetch_text(feed, timeout=20)
    except Exception:
        return out
    for it in re.findall(r"<(?:item|entry)\b.*?</(?:item|entry)>", x, re.S | re.I):
        t = re.search(r"<title[^>]*>(.*?)</title>", it, re.S | re.I)
        lk = re.search(r"<link>([^<]+)</link>", it) or re.search(r"<link[^>]+rel=['\"]alternate['\"][^>]+href=['\"]([^'\"]+)", it)
        if t and lk:
            tt = re.sub(r"\s+", " ", clean_html(re.sub(r"<!\[CDATA\[|\]\]>", "", t.group(1)))).strip()
            if tt:
                out[tt[:160]] = lk.group(1).strip()
                d = re.search(r"<(?:pubDate|published|updated)[^>]*>([^<]+)<", it)
                if d:
                    try:
                        txt_d = d.group(1).strip()
                        dt_p = (parsedate_to_datetime(txt_d) if "," in txt_d else datetime.fromisoformat(txt_d.replace("Z", "+00:00")))
                        _DATAS_FEED[lk.group(1).strip()] = dt_p.astimezone(now_sp().tzinfo).replace(tzinfo=None)
                    except Exception:
                        pass
    return out


def foto_pagina(url: str) -> Dict[str, Any]:
    """O que a pagina mostra: links com titulo (noticias, editais, RSS, Google News, qualquer site) + frases do texto."""
    sp = urllib.parse.urlsplit(url)
    # Google Noticias (/search?q=...) -> converte automaticamente para o feed RSS oficial (/rss/search?q=...)
    if "news.google.com" in sp.netloc.lower() and sp.path.startswith("/search"):
        rss_url = urllib.parse.urlunsplit((sp.scheme, sp.netloc, "/rss" + sp.path, sp.query, ""))
        links = _links_do_feed(rss_url)
        sig = hashlib.sha1("\n".join(sorted(links.keys())).encode("utf-8")).hexdigest()
        return {"sig": sig, "links": links, "frases": []}
    html = fetch_text(url, timeout=20)
    # Se a propria URL ja e um feed RSS/Atom direto
    if re.match(r"^\s*(?:<\?xml|<rss\b|<feed\b)", html[:300], re.I):
        links = _links_do_feed(url)
        sig = hashlib.sha1("\n".join(sorted(links.keys())).encode("utf-8")).hexdigest()
        return {"sig": sig, "links": links, "frases": []}
    feed = _feed_da_pagina(url, html)
    html = re.sub(r"<(script|style|noscript)\b.*?</\1>", " ", html, flags=re.S | re.I)
    links: Dict[str, str] = _links_do_feed(feed) if feed else {}
    for href, txt in re.findall(r'<a\b[^>]*href="([^"#]+)"[^>]*>(.*?)</a>', html, re.S | re.I):
        t = re.sub(r"\s+", " ", clean_html(txt)).strip()
        if len(t) >= 18 and not re.search(r"^(leia mais|saiba mais|ver mais|acessar|clique aqui)", t, re.I):
            links[t[:160]] = urllib.parse.urljoin(url, href)
    texto = re.sub(r"\s+", " ", clean_html(html))
    frases = [f.strip() for f in re.split(r"(?<=[.!?])\s+", texto) if 30 <= len(f.strip()) <= 220]
    return {"sig": hashlib.sha1(texto.encode("utf-8")).hexdigest(), "links": links, "frases": frases[:400]}


def _hash_conteudo(titulo: str, resumo: str = "") -> str:
    """Impressao digital do conteudo (titulo + inicio do resumo) para nunca enviar dado repetido."""
    base = f"{norm(titulo).strip()[:120]}|{norm(resumo).strip()[:120]}".strip("|")
    return hashlib.sha1(base.encode("utf-8")).hexdigest()[:12] if base else ""


def checar_vigias(tg: TelegramClient, vst: Dict[str, Any], fontes: List[Dict[str, str]]) -> int:
    enviados = 0
    for chat_id, ch in (vst.get("chats") or {}).items():
        if not ch.get("autorizado"):
            continue
        hashes_chat = set(ch.get("materias_hashes") or [])
        for v in ch.get("vigias", []):
            try:
                if v["termo"].startswith("http"):
                    foto = foto_pagina(v["termo"])
                    migrando = "ja_vistos" not in v  # vigia antigo: so registra, sem despejar tudo
                    ja = set(v.get("ja_vistos") or []) | set((v.get("links") or {}).keys())
                    ja_urls = set(v.get("urls_vistas") or [])
                    enviados_chat = set(ch.get("materias_enviadas") or [])  # nao repete nem entre vigias do grupo
                    materias_atuais = [(_chave_url(u), t, u) for t, u in foto["links"].items() if eh_materia(t, u)]
                    if "urls_vistas" not in v or v.get("chave_v") != 3:
                        # 1a vez com o filtro novo (so materias reais, sem menu/transparencia): registra sem despejar
                        ja_urls |= {k for k, _t, _u in materias_atuais}
                        migrando = True
                        v["chave_v"] = 3
                    novos_l, vistos_agora = [], set()
                    for k, t, u in materias_atuais:
                        if k in ja_urls or k in enviados_chat or k in vistos_agora:
                            continue
                        vistos_agora.add(k)
                        novos_l.append((t, u))
                    enviados_ok: List[Tuple[str, str]] = []
                    if v.get("sig") and novos_l and not migrando:
                        cab_nov = (f"🔥 <b>NOVIDADE</b> em {esc(urllib.parse.urlsplit(v['termo']).netloc.replace('www.', ''))} "
                                   f"({now_sp().strftime('%d/%m %H:%M')})")
                        _LISTA_CACHE.clear()
                        novos_l.sort(key=lambda x: (not _CONCURSO.search(x[0]),))  # concurso/edital primeiro
                        pares_validos: List[Tuple[str, str, str]] = []
                        for t, u in novos_l[:8]:
                            titulo, data_m, _cat = partes_titulo(t)
                            res, quando = resumo_materia(u)
                            if not quando and not data_m:
                                dt_i = _data_do_item(t, u)
                                if dt_i:
                                    quando = dt_i.strftime("%d/%m/%Y") + (f" às {dt_i.strftime('%Hh%M')}" if dt_i.hour or dt_i.minute else "")
                            if not res and not quando and not data_m and not re.search(r"\.pdf($|\?)", u, re.I):
                                continue  # pagina sem data e sem conteudo real (ex.: menu vazio): nunca mandar zerado
                            hc = _hash_conteudo(titulo, res)
                            if hc and hc in hashes_chat:
                                continue  # ja enviado neste chat (mesmo titulo/resumo por outro link ou vigia)
                            if res and not re.search(r"\.gov\.br/", u, re.I):
                                res_pt, lang = traduzir(res)
                                if lang and lang != "pt":
                                    res = res_pt + f" (traduzido do {_IDIOMA.get(lang, lang)})"
                            icone = "📢⚠️ <b>CONCURSO / EDITAL</b>\n" if _CONCURSO.search(t) else ""
                            bloco = (f'{icone}🆕 <a href="{esc(u)}"><b>{esc(titulo)}</b></a>'
                                     + (f"\n🕒 Publicado em {quando or data_m}" if (quando or data_m) else "")
                                     + (f"\n{esc(res)}" if res else ""))
                            if hc:
                                hashes_chat.add(hc)
                            pares_validos.append((t, u, bloco))
                            if len(pares_validos) >= 5:
                                break
                        if pares_validos:
                            sem_foto = [cab_nov]
                            for t, u, bloco in pares_validos:
                                enviados_ok.append((t, u))
                                if imagem_materia(u) and len(cab_nov + bloco) < 1000:
                                    enviar_com_foto(tg, chat_id, cab_nov + "\n\n" + bloco, u)
                                    enviados += 1
                                    continue
                                sem_foto.append(bloco)
                            if len(novos_l) > len(pares_validos) and len(pares_validos) == 5:
                                sem_foto.append(f"<i>+{len(novos_l) - 5} outras novidades na página.</i>")
                            if len(sem_foto) > 1:
                                tg.send_message(chat_id, "\n\n".join(sem_foto))
                                enviados += 1
                    v["urls_vistas"] = list(dict.fromkeys(list(v.get("urls_vistas") or []) + [k for k, _t, _u in materias_atuais]))[-5000:]
                    ch["materias_enviadas"] = list(dict.fromkeys(list(ch.get("materias_enviadas") or []) + [_chave_url(u) for _t, u in enviados_ok]))[-2000:]
                    ch["materias_hashes"] = list(dict.fromkeys(list(ch.get("materias_hashes") or []) + list(hashes_chat)))[-2000:]
                    v["ja_vistos"] = []
                    v["sig"], v["links"] = foto["sig"], {}
                    v.pop("frases", None)
                    continue
                pal = palavras(v["termo"])
                enviados_chat = set(ch.get("materias_enviadas") or [])
                novos = [f for f in juntar(v["termo"], fontes, 48) if (f["id"] or f["link"]) not in v["vistos"]]
                for f in novos[:3]:
                    v["vistos"].append(f["id"] or f["link"])
                    ku = _chave_url(f["link"]) if f.get("link") else ""
                    if ku and ku in enviados_chat:
                        continue  # ja enviado neste chat por outro vigia
                    d = idade_txt(datetime.fromisoformat(f["dt"]))
                    cor = "📢⚠️" if _CONCURSO.search(f["titulo"]) else ("🟢" if f["oficial"] else "📰")
                    res_txt = ""
                    r_m = ""
                    try:
                        r_m, _q = resumo_materia(f["link"])
                        if r_m:
                            r_pt, lang = (r_m, "pt") if re.search(r"\.gov\.br/", f["link"], re.I) else traduzir(r_m)
                            nota = f" (traduzido do {_IDIOMA.get(lang, lang)})" if lang and lang != "pt" and lang in _IDIOMA else ""
                            res_txt = f"\n\n📝 {esc(r_pt[:360])}{nota}"
                    except Exception:
                        pass
                    hc = _hash_conteudo(f["titulo"], r_m)
                    if hc and hc in hashes_chat:
                        continue  # conteudo identico ja enviado neste chat
                    if hc:
                        hashes_chat.add(hc)
                    if ku:
                        enviados_chat.add(ku)
                    card = (f"{cor} <b>ATUALIZAÇÃO · {esc(v['termo'].upper()[:45])}</b>\n"
                            f'<a href="{esc(f["link"])}"><b>{esc(f["titulo"][:200])}</b></a>'
                            f"{res_txt}\n\n"
                            f"<i>🕒 {d or 'agora'} · {'🏛️' if f['oficial'] else '📰'} {esc(f['fonte'][:50])}"
                            f"{'' if f['oficial'] else ' (imprensa)'}</i>")
                    enviar_com_foto(tg, chat_id, card, f["link"])
                    enviados += 1
                ch["materias_enviadas"] = list(dict.fromkeys(list(ch.get("materias_enviadas") or []) + list(enviados_chat)))[-2000:]
                ch["materias_hashes"] = list(dict.fromkeys(list(ch.get("materias_hashes") or []) + list(hashes_chat)))[-2000:]
                for f in novos[3:]:
                    v["vistos"].append(f["id"] or f["link"])
                v["vistos"] = v["vistos"][-300:]
            except Exception as e:
                print(f"[vigia] erro em '{v.get('termo')}': {e}")
    return enviados


def _normalizar_alvo(txt: str) -> str:
    t = (txt or "").strip()
    if re.match(r"^www\.[a-z0-9.-]+\.[a-z]{2,}", t, re.I):
        return "https://" + t
    return t


def novo_vigia(termo: str, fontes: List[Dict[str, str]]) -> Dict[str, Any]:
    """Cria o vigia marcando o que JA existe como visto: so avisa coisa nova daqui para frente."""
    termo = _normalizar_alvo(termo)
    v: Dict[str, Any] = {"termo": termo, "criado": now_sp().strftime("%d/%m %H:%M"), "vistos": []}
    if termo.startswith("http"):
        try:
            foto = foto_pagina(termo)
            v["sig"], v["ja_vistos"] = foto["sig"], list(foto["links"].keys())[-1500:]
        except Exception:
            v["sig"] = ""
    else:
        v["vistos"] = [f["id"] or f["link"] for f in juntar(termo, fontes, 24 * 30, ao_vivo=False)][-300:]
        v["vistos"] += [n["link"] for n in noticias_ao_vivo(termo, 48)]
    return v


def markup_lista(ch: Dict[str, Any]) -> Dict[str, Any]:
    linhas = [[{"text": f"🛑 Parar: {v['termo'][:28]}", "callback_data": f"v:pp:{i}"}] for i, v in enumerate(ch.get("vigias", []))]
    return {"inline_keyboard": linhas[:10] + MENU["inline_keyboard"][:1]}


CFG: Dict[str, Any] = {}
FONTES_PATH: List[str] = []


def politico_do_termo(termo: str) -> Optional[Dict[str, Any]]:
    t = norm(termo)
    for grupo in ("executivo", "vereadores"):
        for p in (CFG.get("politicos_junqueiropolis") or {}).get(grupo, []):
            nomes = [p.get("nome_destaque", "")] + list(p.get("aliases") or [])
            h = re.search(r"instagram\.com/([A-Za-z0-9_.]+)", p.get("instagram", "") or "")
            if h:
                nomes.append(h.group(1))
            if any(len(norm(n).strip()) >= 5 and norm(n).strip() in t for n in nomes if norm(n).strip() not in ("prefeito", "vereador")):
                return p
    # so o primeiro nome / apelido ("Bruno", "Batata"): vale se for UM politico so
    termo_pal = set(norm(termo).split()) - {"vereador", "vereadora", "prefeito", "vice", "junqueiropolis"}
    if not termo_pal:
        return None
    cands = []
    for grupo in ("executivo", "vereadores"):
        for p in (CFG.get("politicos_junqueiropolis") or {}).get(grupo, []):
            tokens = set(norm(" ".join([p.get("nome_destaque", "")] + list(p.get("aliases") or []))).split())
            if termo_pal <= tokens:
                cands.append(p)
    return cands[0] if len(cands) == 1 else None


def ambiguo(termo: str) -> List[str]:
    """Nomes de politicos que batem com o termo quando ha mais de um (ex.: 'Adriano')."""
    if politico_do_termo(termo):
        return []
    termo_pal = set(norm(termo).split()) - {"vereador", "vereadora", "prefeito", "vice", "junqueiropolis"}
    if not termo_pal:
        return []
    nomes = []
    for grupo in ("executivo", "vereadores"):
        for p in (CFG.get("politicos_junqueiropolis") or {}).get(grupo, []):
            tokens = set(norm(" ".join([p.get("nome_destaque", "")] + list(p.get("aliases") or []))).split())
            if termo_pal <= tokens:
                nomes.append(re.sub(r"\s*\(.*$", "", p.get("nome_destaque", "")))
    return nomes if len(nomes) > 1 else []


def ultimos_ig(p: Dict[str, Any], desde: Optional[datetime] = None, n: int = 3) -> List[str]:
    """Posts do perfil pela API oficial da Meta (secret META_TOKEN). Com 'desde': todos os posts do periodo.
    Stories a Meta nao libera."""
    import json as _json
    import urllib.request as _ur
    token = os.environ.get("META_TOKEN", "").strip()
    conf = CFG.get("instagram_monitor") or {}
    h = re.search(r"instagram\.com/([A-Za-z0-9_.]+)", p.get("instagram", "") or "")
    if not h:
        return ["📸 Não tenho o Instagram dessa pessoa cadastrado."]
    handle = h.group(1)
    if handle in (conf.get("sem_acesso") or {}):
        return [f"📸 @{handle} é conta pessoal: a Meta só deixa ler contas profissionais."]
    if not token or not conf.get("ig_user_id"):
        return ["📸 Instagram ainda desligado (falta o secret META_TOKEN no GitHub)."]
    limite = 50 if desde else n
    campos = f"business_discovery.username({handle}){{media.limit({limite}){{caption,timestamp,permalink,media_type}}}}"
    url = (f"https://graph.facebook.com/{conf.get('versao_api', 'v27.0')}/{conf['ig_user_id']}?fields="
           + urllib.parse.quote(campos, safe="(){},.") + "&access_token=" + urllib.parse.quote(token))
    try:
        with _ur.urlopen(_ur.Request(url), timeout=25) as r:
            dados = _json.loads(r.read().decode("utf-8"))
    except Exception as e:
        print(f"[vigia] instagram {handle}: {e}")
        return [f"📸 Não consegui ler o Instagram de @{handle} agora (a Meta recusou ou o token venceu)."]
    posts = []
    for m in ((dados.get("business_discovery") or {}).get("media") or {}).get("data", []):
        try:
            dtp = datetime.strptime(m["timestamp"][:19], "%Y-%m-%dT%H:%M:%S") - timedelta(hours=3)
        except Exception:
            continue
        if desde and dtp < desde:
            continue
        posts.append((dtp, m))
    if not posts:
        return [f"📸 Nenhum post de @{handle} no período."]
    out = []
    detalhado = len(posts) <= 4
    for dtp, m in posts[:15]:
        tipo = {"VIDEO": "reel", "CAROUSEL_ALBUM": "carrossel", "IMAGE": "foto"}.get(m.get("media_type", ""), "post")
        leg = re.sub(r"\s+", " ", m.get("caption") or "(sem legenda)").strip()
        corte = 400 if detalhado else 140
        out.append(f"📸 <b>{dtp.strftime('%d/%m')}</b> {tipo} · {esc(leg[:corte])}{'…' if len(leg) > corte else ''} "
                   f'<a href="{esc(m.get("permalink", ""))}">ver</a>')
    if len(posts) > 15:
        out.append(f"<i>+{len(posts) - 15} posts mais antigos no período.</i>")
    if desde and len(posts) >= limite:
        out.append("<i>(a Meta devolve no máximo 50 posts por consulta)</i>")
    return [f"<b>{len(posts)} post(s) no período</b>"] + out


def tce_do_politico(p: Dict[str, Any], desde: datetime) -> List[str]:
    """Pagamentos da Prefeitura no nome do politico (TCE-SP, historico do Monitoramento)."""
    tce = (load_json(FONTES_PATH[0].replace("state.json", "tce_hist.json"), {}) or {}).get("tce_hist", {}) if FONTES_PATH else {}
    nome = p.get("nome_destaque", "")
    regs = []
    for mes, d in tce.items():
        for r in (d.get("pessoas") or {}).get(nome, []):
            try:
                dt_r = datetime.strptime(r["dt"], "%d/%m/%Y")
            except Exception:
                continue
            if dt_r >= desde and r.get("vl", 0) > 0:
                regs.append((dt_r, r))
    if not regs:
        return []
    regs.sort(key=lambda x: x[0], reverse=True)
    total = sum(r["vl"] for _, r in regs)
    linhas = [f"<b>💰 TCE: {len(regs)} pagamento(s) da Prefeitura no nome dele, total R$ "
              + f"{total:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + "</b> (o TCE não informa o motivo)"]
    for d_, r in regs[:5]:
        linhas.append(f"• {d_.strftime('%d/%m/%Y')}: R$ " + f"{r['vl']:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
                      + f" (empenho {esc(r.get('emp', ''))})")
    linhas.append('<a href="https://transparencia.tce.sp.gov.br/municipio/junqueiropolis">Portal do TCE-SP</a>')
    return linhas


def _periodo(txt: str) -> Tuple[Optional[datetime], int, str]:
    """'mes' -> desde dia 1; '3 meses' -> 90 dias; '7 dias'; padrao 30 dias. Retorna (desde, horas, rotulo)."""
    agora = now_sp().replace(tzinfo=None)
    t = norm(txt)
    if re.search(r"\bmes( atual)?\b|\bmes$|este mes", t) and not re.search(r"\d+\s*mes", t):
        desde = agora.replace(day=1, hour=0, minute=0)
        return desde, max(24, int((agora - desde).total_seconds() // 3600) + 1), "mês atual"
    m = re.search(r"(\d+)\s*(mes|meses|dia|dias|ano|anos)", t)
    if m:
        n = int(m.group(1))
        dias = n * (30 if m.group(2).startswith("mes") else 365 if m.group(2).startswith("ano") else 1)
        dias = min(dias, 365)
        un = {"mes": "mês", "meses": "meses", "dia": "dia", "dias": "dias", "ano": "ano", "anos": "anos"}[m.group(2)]
        if n > 1 and un in ("mês", "dia", "ano"):
            un = {"mês": "meses", "dia": "dias", "ano": "anos"}[un]
        return agora - timedelta(days=dias), dias * 24, f"últimos {n} {un}"
    desde = agora.replace(day=1, hour=0, minute=0)  # padrao: SO o mes atual (nada antigo)
    return desde, max(24, int((agora - desde).total_seconds() // 3600) + 1), "mês atual"


def ultimos_sobre(termo: str, fontes: List[Dict[str, str]], periodo: str = "") -> str:
    """Posts + pagamentos TCE + documentos e noticias do periodo (mais recentes primeiro)."""
    desde, horas, rotulo = _periodo(periodo)
    if termo.strip().startswith("http"):
        return ultimos_do_link(termo.strip(), desde, rotulo)
    partes = [f"<b>📌 {esc(termo)} — {rotulo}:</b>"]
    p = politico_do_termo(termo)
    if p and (CFG.get("instagram_monitor") or {}).get("ativo", True):
        partes.append(f"<b>Instagram de {esc(p.get('nome_destaque', ''))}</b> (posts e reels; stories a Meta não libera):")
        partes.append("\n".join(ultimos_ig(p, desde=desde)))
    if p:
        tce = tce_do_politico(p, desde)
        if tce:
            partes.append("\n".join(tce))
    busca = f"{_nome_completo(p)} (Junqueirópolis)" if p else termo
    achados = juntar(termo, fontes, horas)
    if achados:
        partes.append(f"<b>Documentos e notícias sobre {esc(busca)}:</b>")
        for f in achados[:8]:
            partes.append(f"{'🏛️' if f['oficial'] else '📰'} <b>{esc(f['fonte'])}</b> · {idade_txt(datetime.fromisoformat(f['dt']))}\n"
                          f"{esc(f['titulo'][:160])}\n{_ln(f['link'])}")
        if len(achados) > 8:
            partes.append(f"<i>+{len(achados) - 8} mais antigos.</i>")
    else:
        partes.append(f"Nenhum documento ou notícia sobre {esc(busca)} no período.")
    return "\n\n".join(partes)


_TRAD_CACHE: Dict[str, Tuple[str, str]] = {}


def traduzir(texto: str) -> Tuple[str, str]:
    """(texto em portugues, idioma original). Tradutor gratuito do Google; se falhar, devolve o original."""
    import json as _json
    t = (texto or "").strip()
    if not t:
        return "", ""
    if t in _TRAD_CACHE:
        return _TRAD_CACHE[t]
    try:
        url = ("https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=pt&dt=t&q="
               + urllib.parse.quote(t[:1500]))
        d = _json.loads(fetch_text(url, timeout=15))
        lang = d[2] if len(d) > 2 else ""
        res = ("".join(seg[0] for seg in d[0] if seg and seg[0]), lang) if lang and not str(lang).startswith("pt") else (t, "pt")
    except Exception as e:
        print(f"[traduzir] {e}")
        res = (t, "")
    _TRAD_CACHE[t] = res
    return res


_IDIOMA = {"en": "inglês", "es": "espanhol", "it": "italiano", "fr": "francês", "de": "alemão", "ja": "japonês"}


def explicar(url: str) -> str:
    """O que o post/materia diz, em portugues (traduz quando vem em outra lingua)."""
    res, _q = resumo_materia(url)
    if not res:
        return ""
    if re.search(r"\.gov\.br/", url, re.I):
        return f"📝 <b>O que é:</b>\n{esc(res)}" if "\n" in res else f"📝 <b>O que é:</b> {esc(res)}"
    pt, lang = traduzir(res)
    nota = f" <i>(traduzido do {_IDIOMA.get(lang, lang)})</i>" if lang and lang != "pt" and lang in _IDIOMA else ""
    return f"📝 <b>O que é:</b> {esc(pt)}{nota}"


def ultimos_do_link(url: str, desde: datetime, rotulo: str) -> str:
    """/ultimos de um LINK: le a pagina (ou o feed do blog, ou Instagram via API da Meta) e lista as materias do periodo."""
    m_ig = re.search(r"instagram\.com/([A-Za-z0-9_.]+)", url, re.I)
    if m_ig and m_ig.group(1).lower() not in ("p", "reel", "reels", "stories", "explore", "accounts"):
        handle = m_ig.group(1)
        linhas_ig = ultimos_ig({"instagram": url}, desde=desde)
        return f"📸 <b>Instagram @{esc(handle)}</b> — {rotulo}:\n\n" + "\n\n".join(linhas_ig)
    try:
        foto = foto_pagina(url)
    except Exception as e:
        return f"Não consegui abrir {esc(url)} agora ({esc(str(e)[:80])})."
    itens, sem_data = [], 0
    vistos = set()
    for t, u in foto["links"].items():
        k = _chave_url(u)
        if k in vistos or not eh_materia(t, u):
            continue
        vistos.add(k)
        dt_i = _data_do_item(t, u)
        if not dt_i:
            sem_data += 1
            continue
        if dt_i >= desde:
            itens.append((dt_i, t, u))
    itens.sort(key=lambda x: x[0], reverse=True)
    site = urllib.parse.urlsplit(url).netloc.replace("www.", "")
    if not itens:
        return (f"📌 <b>{esc(site)}</b> — {rotulo}: nenhuma publicação nova no período."
                + (f"\n<i>{sem_data} item(ns) da página sem data visível.</i>" if sem_data else ""))
    blocos = [f"📌 <b>{esc(site)}</b> — {rotulo}: {len(itens)} publicação(ões)"]
    for n_i, (dt_i, t, u) in enumerate(itens[:8]):
        titulo, _d, _c = partes_titulo(t)
        quando = dt_i.strftime("%d/%m/%Y") + (f" às {dt_i.strftime('%Hh%M')}" if dt_i.hour or dt_i.minute else "")
        exp = explicar(u) if n_i < 5 else ""  # explica (e traduz) os 5 mais novos
        blocos.append(f'🆕 <a href="{esc(u)}"><b>{esc(titulo)}</b></a>\n🕒 {quando}' + (f"\n{exp}" if exp else ""))
    if len(itens) > 8:
        blocos.append(f"<i>+{len(itens) - 8} mais antigas no período.</i>")
    return "\n\n".join(blocos)


def botoes_periodo(ch: Dict[str, Any], termo: str) -> Dict[str, Any]:
    h = hashlib.sha1(termo.encode("utf-8")).hexdigest()[:8]
    ch.setdefault("ultimos", {})[h] = termo[:200]
    return {"inline_keyboard": [[{"text": "📅 Hoje e ontem", "callback_data": f"v:ul:{h}:2 dias"},
                                 {"text": "7 dias", "callback_data": f"v:ul:{h}:7 dias"}],
                                [{"text": "3 meses", "callback_data": f"v:ul:{h}:3 meses"},
                                 {"text": "6 meses", "callback_data": f"v:ul:{h}:6 meses"}],
                                [{"text": "👀 Vigiar", "callback_data": f"v:vg:{h}"}]]}


def lista_vigias(ch: Dict[str, Any]) -> str:
    vs = ch.get("vigias", [])
    if not vs:
        return "Você ainda não está vigiando nada neste grupo. Toque em 👀 Vigiar."
    return "<b>👀 Vigiando neste grupo:</b>\n" + "\n".join(
        f"{i}. {esc(v['termo'])} <i>(desde {v['criado']})</i>" for i, v in enumerate(vs, 1)) + \
        "\n\nToque em 🛑 para parar um deles."


# ---------------------------------------------------------------- mensagens
def tratar(tg: TelegramClient, vst: Dict[str, Any], upd: Dict[str, Any], fontes: List[Dict[str, str]]) -> None:
    cb = upd.get("callback_query")
    msg = upd.get("message")
    if cb:
        chat_id = str(cb["message"]["chat"]["id"])
        uid = cb["from"]["id"]
        data = cb.get("data", "")
    elif msg:
        chat_id = str(msg["chat"]["id"])
        uid = msg.get("from", {}).get("id", 0)
        data = ""
    else:
        return
    chats = vst.setdefault("chats", {})
    ch = chats.setdefault(chat_id, {"autorizado": False, "vigias": [], "aguardando": {}})
    if uid == OWNER_ID and not ch["autorizado"]:
        ch["autorizado"] = True  # o Jeff falando no grupo liga o bot ali
        tg.send_message(chat_id, "✅ Vigia JP ligado neste grupo. Cada grupo tem a sua própria lista de vigias.",
                        reply_markup=MENU)
    if not ch["autorizado"]:
        return  # grupo nao autorizado: fica quieto

    det = ch.setdefault("detetives", {"ligado": True, "cidades": ["junqueiropolis"], "vistos": [], "limite_dia": 8})
    if cb and data.startswith("v:dt:"):
        tg.answer_callback_query(cb["id"])
        op = data[5:]
        if op == "menu":
            lim = int(det.get("limite_dia") or 8)
            n_hoje = int(det.get("n_dia") or 0) if det.get("dia") == now_sp().strftime("%Y-%m-%d") else 0
            tg.send_message(
                chat_id,
                "<b>🕵️ Detetives (Investigação Contínua)</b>\n"
                "Sherlock varre todas as edições recentes do Diário Oficial, rankeia a pista mais importante, "
                "conecta casos reincidentes e o Watson confere no TCE/CEIS.\n"
                f"Situação: <b>{'▶️ Ativo (24h, com limitador)' if det['ligado'] else '⏸️ Pausado'}</b> · "
                f"Hoje: <b>{n_hoje}/{lim}</b>\n"
                "Para incluir cidade: <code>investigar Dracena</code>",
                reply_markup=det_menu(det),
            )
        elif op == "agora":
            DET_PEDIDOS.append(chat_id)
            tg.send_message(chat_id, "🕵️ Sherlock está varrendo as edições do Diário e publicações recentes...")
        elif op == "cid":
            tg.send_message(chat_id, "🏙️ Investigando: " + ", ".join(dt.nome_cidade(c) for c in det["cidades"])
                            + "\nPara incluir: <code>investigar Tupi Paulista</code> · Para tirar: <code>parar investigar Dracena</code>",
                            reply_markup=det_menu(det))
        elif op == "casos":
            tg.send_message(chat_id, dt.resumo_casos(det), reply_markup=det_menu(det))
        elif op == "limite":
            opcoes = [4, 8, 15, 30]
            atual = int(det.get("limite_dia") or 8)
            prox = opcoes[(opcoes.index(atual) + 1) % len(opcoes)] if atual in opcoes else 8
            det["limite_dia"] = prox
            tg.send_message(
                chat_id,
                f"🎚️ Limitador ajustado para <b>{prox} envio(s) automático(s) por dia</b>.\n"
                "Se cansar, toque em <b>⏸️ Pausar</b> a qualquer momento.",
                reply_markup=det_menu(det),
            )
        elif op == "onoff":
            det["ligado"] = not det["ligado"]
            lim = int(det.get("limite_dia") or 8)
            tg.send_message(
                chat_id,
                f"▶️ <b>Detetives despausados!</b> Enviando novidades automaticamente (qualquer hora, limite de {lim}/dia)."
                if det["ligado"]
                else "⏸️ <b>Diário/Detetives pausados.</b> Não mando nada automático até você despausar (ainda pode tocar em 🕵️ Investigar agora).",
                reply_markup=det_menu(det),
            )
        return
    if cb:
        if data.startswith("v:ul:"):
            _, _, h, per = data.split(":", 3)
            termo = (ch.get("ultimos") or {}).get(h)
            tg.answer_callback_query(cb["id"], "Buscando...")
            if termo:
                tg.send_message(chat_id, ultimos_sobre(termo, fontes, per), reply_markup=botoes_periodo(ch, termo))
        elif data.startswith("v:jn:"):
            _, _, h, hs = data.split(":")
            frase = (ch.get("ultimos") or {}).get(h)
            tg.answer_callback_query(cb["id"], "Buscando...")
            if frase:
                tg.send_message(chat_id, verificar(frase, fontes, horas=int(hs)), reply_markup=acoes_resultado(ch, frase))
        elif data.startswith("v:vg:"):
            frase = (ch.get("ultimos") or {}).get(data[5:])
            if not frase:
                tg.answer_callback_query(cb["id"], "Esse assunto saiu da memória, mande de novo.")
            elif any(v["termo"] == frase for v in ch["vigias"]):
                tg.answer_callback_query(cb["id"], "Já estou vigiando isso.")
            else:
                ch["vigias"].append(novo_vigia(frase, fontes))
                tg.answer_callback_query(cb["id"], "👀 Vigiando!")
                tg.send_message(chat_id, f"👀 Comecei a vigiar: <b>{esc(frase)}</b>\nAviso o que for <b>novo</b>. "
                                         "Agora, o mais recente:")
                tg.send_message(chat_id, ultimos_sobre(frase, fontes), reply_markup=botoes_periodo(ch, frase))
        elif data.startswith("v:pp:"):
            try:
                ch["vigias"].pop(int(data[5:]))
                tg.answer_callback_query(cb["id"], "🛑 Parei de vigiar.")
            except Exception:
                tg.answer_callback_query(cb["id"], "Já tinha parado.")
            tg.send_message(chat_id, lista_vigias(ch), reply_markup=markup_lista(ch))
        elif data == "v:lista":
            tg.answer_callback_query(cb["id"])
            tg.send_message(chat_id, lista_vigias(ch), reply_markup=markup_lista(ch))
        elif data in ("v:verificar", "v:vigiar"):
            tg.answer_callback_query(cb["id"])
            ch["aguardando"][str(uid)] = data[2:]
            pergunta = ("O que você quer <b>verificar</b>? Mande uma frase ou um link." if data == "v:verificar" else
                        "O que você quer que eu <b>vigie</b>? Mande uma frase, um tema ou o link de uma página.")
            tg.send_message(chat_id, pergunta, reply_markup={"force_reply": True,
                                                             "input_field_placeholder": "Escreva aqui"})
        return

    texto = (msg.get("text") or "").strip()
    if not texto:
        return
    privado = msg["chat"].get("type") == "private"
    m_men = re.match(r"^@vigiajpbot\b[\s,:-]*(.*)$", texto, re.I)
    chamado_direto = bool(m_men)
    if m_men:
        texto = m_men.group(1).strip()
        if not texto:
            tg.send_message(chat_id, "<b>Vigia JP</b>\n🔍 <b>Verificar</b>: pergunto nas fontes oficiais se algo é verdade.\n"
                                     "👀 <b>Vigiar</b>: fico de olho e aviso quando sair coisa nova.", reply_markup=MENU)
            return
    resp_a = (msg.get("reply_to_message") or {}).get("from") or {}
    if not privado and not chamado_direto and resp_a.get("is_bot") and (resp_a.get("username") or "").lower() == "vigiajpbot":
        chamado_direto = True
    raw_cmd, _, resto = texto.partition(" ")
    if "@" in raw_cmd and raw_cmd.startswith("/"):
        alvo_bot = raw_cmd.split("@", 1)[1].lower()
        if alvo_bot and alvo_bot != "vigiajpbot":
            return  # comando direcionado a outro bot do grupo (ex.: Monitoramento JP)
    cmd = raw_cmd.split("@")[0].lower()
    acao = ch["aguardando"].pop(str(uid), None)
    if re.match(r"^/?(pausar|parar)\s+(di[aá]rio|detetives?)$", texto, re.I):
        det["ligado"] = False
        tg.send_message(chat_id, "⏸️ <b>Diário/Detetives pausados.</b> Quando quiser voltar, toque em ▶️ Despausar ou escreva <code>voltar diario</code>.",
                        reply_markup=det_menu(det))
        return
    if re.match(r"^/?(despausar|voltar|ligar)\s+(di[aá]rio|detetives?)$", texto, re.I):
        det["ligado"] = True
        lim = int(det.get("limite_dia") or 8)
        tg.send_message(chat_id, f"▶️ <b>Diário/Detetives despausados!</b> Enviando novidades automaticamente (limite {lim}/dia).",
                        reply_markup=det_menu(det))
        return
    if cmd == "/detetives":
        lim = int(det.get("limite_dia") or 8)
        n_hoje = int(det.get("n_dia") or 0) if det.get("dia") == now_sp().strftime("%Y-%m-%d") else 0
        tg.send_message(
            chat_id,
            "<b>🕵️ Detetives (Investigação Contínua)</b>\n"
            f"Situação: <b>{'▶️ Ativo (24h, com limitador)' if det['ligado'] else '⏸️ Pausado'}</b> · Hoje: <b>{n_hoje}/{lim}</b>",
            reply_markup=det_menu(det),
        )
        return
    if re.match(r"^/?investigar$", texto, re.I):
        DET_PEDIDOS.append(chat_id)
        tg.send_message(chat_id, "🕵️ Sherlock está varrendo as edições do Diário e publicações recentes...")
        return
    m_inv = re.match(r"^/?(parar\s+)?investigar\s+(.+)$", texto, re.I)
    if m_inv:
        slug = dt.slug_cidade(m_inv.group(2))
        if m_inv.group(1):
            if slug in det["cidades"]:
                det["cidades"].remove(slug)
            tg.send_message(chat_id, f"🛑 Parei de investigar {dt.nome_cidade(slug)}.", reply_markup=DET_MENU)
        elif slug in det["cidades"]:
            tg.send_message(chat_id, f"Já estou investigando {dt.nome_cidade(slug)}.", reply_markup=DET_MENU)
        elif dt.cidades_ok(slug):
            det["cidades"].append(slug)
            tg.send_message(chat_id, f"🕵️ Combinado: {dt.nome_cidade(slug)} entrou na investigação. Leio o Diário Oficial "
                                     "de lá; o TCE para comparar por enquanto só tenho de Junqueirópolis.", reply_markup=DET_MENU)
            DET_PEDIDOS.append(chat_id)
        else:
            tg.send_message(chat_id, f"Não achei o Diário Oficial de {esc(m_inv.group(2))} no site da prefeitura "
                                     f"(www.{slug}.sp.gov.br). Confira o nome da cidade.")
        return
    alvo_txt = resto if cmd in ("/verificar", "/vigiar", "/ultimos", "/recentes") else (texto if acao else "")
    amb = ambiguo(alvo_txt) if alvo_txt.strip() else []
    if amb:
        if acao:
            ch["aguardando"][str(uid)] = acao  # continua esperando a resposta certa
        tg.send_message(chat_id, f"🤔 Tem mais de um político com esse nome em Junqueirópolis: <b>{esc(' ou '.join(amb))}</b>?\n"
                                 "Mande o nome completo, por exemplo: " + (f"<code>{cmd} {esc(amb[0])}</code>"
                                 if cmd.startswith("/") else f"<code>{esc(amb[0])}</code>"))
        return
    if cmd in ("/start", "/menu", "/ajuda"):
        tg.send_message(chat_id, "<b>Vigia JP</b>\n🔍 <b>Verificar</b>: pergunto nas fontes oficiais se algo é verdade.\n"
                                 "👀 <b>Vigiar</b>: fico de olho e aviso quando sair coisa nova.", reply_markup=MENU)
    elif cmd == "/verificar" or acao == "verificar" or ((privado or chamado_direto) and not cmd.startswith("/") and not acao) or (
            not privado and not cmd.startswith("/") and not acao and re.match(r"^(https?://|www\.)\S+$", texto, re.I)):
        alvo = _normalizar_alvo(resto if cmd == "/verificar" else texto)
        if alvo:
            tg.send_message(chat_id, verificar(alvo, fontes), reply_markup=acoes_resultado(ch, alvo))
        else:
            tg.send_message(chat_id, "Mande: /verificar sua frase ou cole um link.", reply_markup=MENU)
    elif cmd == "/vigiar" or acao == "vigiar":
        alvo = _normalizar_alvo(resto if cmd == "/vigiar" else texto)
        if not alvo:
            tg.send_message(chat_id, "Mande: /vigiar seu tema.")
        elif any(v["termo"].strip().rstrip("/").lower() == alvo.strip().rstrip("/").lower() for v in ch["vigias"]):
            tg.send_message(chat_id, f"👀 Já estou vigiando <b>{esc(alvo)}</b> neste grupo (não dupliquei).", reply_markup=markup_lista(ch))
        elif len(ch["vigias"]) >= 30:
            tg.send_message(chat_id, "Já são 30 vigias neste grupo. Pare algum com /parar.")
        else:
            ch["vigias"].append(novo_vigia(alvo, fontes))
            tg.send_message(chat_id, f"👀 Comecei a vigiar: <b>{esc(alvo)}</b>\nDaqui para frente aviso tudo o que for "
                                     "<b>novo</b>, com a fonte e a data. Agora, o mais recente:")
            tg.send_message(chat_id, ultimos_sobre(alvo, fontes), reply_markup=botoes_periodo(ch, alvo))
    elif cmd in ("/ultimos", "/recentes"):
        m_p = re.search(r"\s*(m[eê]s( atual)?|\d+\s*(?:m[eê]s|meses|dias?|anos?))\s*$", resto.strip(), re.I)
        termo = resto.strip()[:m_p.start()].strip() if m_p else resto.strip()
        if not termo:
            tg.send_message(chat_id, "Mande: /ultimos Neto Furini (ou /ultimos Neto Furini 6 meses)", reply_markup=MENU)
        else:
            tg.send_message(chat_id, ultimos_sobre(termo, fontes, m_p.group(1) if m_p else ""),
                            reply_markup=botoes_periodo(ch, termo))
    elif cmd in ("/vigias", "/lista"):
        tg.send_message(chat_id, lista_vigias(ch), reply_markup=markup_lista(ch))
    elif cmd == "/parar":
        try:
            ch["vigias"].pop(int(resto.strip()) - 1)
            tg.send_message(chat_id, "🛑 Parei de vigiar.\n\n" + lista_vigias(ch), reply_markup=MENU)
        except Exception:
            tg.send_message(chat_id, "Use o número da lista: /parar 2")
    elif re.search(r"o que (voce|você) est[aá] vigiando", texto.lower()):
        tg.send_message(chat_id, lista_vigias(ch), reply_markup=MENU)
    elif cmd.startswith("/") and cmd not in ("/start", "/menu", "/ajuda"):
        tg.send_message(chat_id, f"Não conheço o comando {esc(cmd)}. Os que eu entendo:\n"
                                 "<code>/verificar frase</code> · <code>/vigiar tema</code> · <code>/ultimos nome</code> · "
                                 "<code>/vigias</code> · <code>/parar 2</code> · <code>investigar cidade</code>", reply_markup=MENU)


def rodar_detetives(tg: TelegramClient, vst: Dict[str, Any], path_state: str, automatico: bool) -> None:
    """Automatico: 24h (qualquer hora/dia) respeitando limitador configuravel e pausa. Pedido: na hora."""
    tce = (load_json(path_state.replace("state.json", "tce_hist.json"), {}) or {}).get("tce_hist", {})
    cache = vst.setdefault("diario_cache", {})
    novidades_oficiais: List[Dict[str, Any]] = []
    try:  # datas das edicoes e publicacoes oficiais recentes registradas pelo Monitoramento JP
        q = (load_json(path_state, {}) or {}).get("queue") or {}
        dt.DATAS.update({it["link"]: it.get("data_dado", "") for it in q.values() if str(it.get("id", "")).startswith("do_")})
        novidades_oficiais = sorted(
            [it for it in q.values() if not str(it.get("id", "")).startswith("do_") and it.get("titulo")],
            key=lambda x: str(x.get("created_at") or ""),
            reverse=True,
        )[:40]
    except Exception:
        pass
    agora = now_sp()
    pedidos = set(DET_PEDIDOS)
    DET_PEDIDOS.clear()
    for chat_id, ch in (vst.get("chats") or {}).items():
        det = ch.get("detetives")
        if not ch.get("autorizado") or not det:
            continue
        pedido = chat_id in pedidos
        if not pedido:
            if not automatico or not det.get("ligado"):
                continue
            dia = agora.strftime("%Y-%m-%d")
            if det.get("dia") != dia:
                det["dia"], det["n_dia"] = dia, 0
            limite_dia = int(det.get("limite_dia") or 8)
            intervalo_min = int(det.get("intervalo_min") or 8)
            ult = det.get("ultimo", "")
            if det["n_dia"] >= limite_dia or (ult and (agora - datetime.fromisoformat(ult)).total_seconds() < intervalo_min * 60):
                continue
        try:
            achou = dt.investigar(tg, chat_id, det, cache, tce, pedido=pedido,
                                  novidades_oficiais=novidades_oficiais if pedido else None)
            if achou:
                det["ultimo"] = agora.isoformat()
                det["n_dia"] = det.get("n_dia", 0) + (0 if pedido else 1)
        except Exception as e:
            print(f"[detetives] {chat_id}: {e}")


def atualizar_fontes(path_state: str) -> None:
    """Pega a versao mais nova do state.json que o Monitoramento JP publicou (sem mexer no que e nosso)."""
    try:
        subprocess.run(["git", "fetch", "-q", "origin", "main"], check=True, timeout=60)
        subprocess.run(["git", "checkout", "origin/main", "--", path_state,
                        path_state.replace("state.json", "tce_hist.json")], check=True, timeout=30)
    except Exception as e:
        print(f"[vigia] nao atualizei state.json: {e}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--listen", type=int, default=420)
    ap.add_argument("--state", default="state/vigia_state.json")
    ap.add_argument("--fontes", default="state/state.json")
    ap.add_argument("--config", default="config.json")
    a = ap.parse_args()
    token = os.environ.get("VIGIA_TOKEN", "").strip()
    if not token:
        print("[vigia] VIGIA_TOKEN nao esta configurado (secret do GitHub). Nada a fazer.")
        return 0
    tg = TelegramClient(token)
    tg.menu_markup = MENU  # menu sempre por ultimo em cada grupo (apaga o anterior)
    cfg = load_json(a.config, {}) or {}
    CFG.update(cfg)
    FONTES_PATH.append(a.fontes)
    vst = load_json(a.state, {}) or {}
    tg.menu_ids = {str(k): v for k, v in (vst.get("menu_ids") or {}).items()}
    fontes = carregar_fontes(a.fontes, cfg)
    fim = time.monotonic() + a.listen
    prox_check = 0.0
    while True:
        restante = int(fim - time.monotonic())
        if restante < 5:
            break
        if time.monotonic() >= prox_check:
            atualizar_fontes(a.fontes)
            fontes = carregar_fontes(a.fontes, cfg)
            n = checar_vigias(tg, vst, fontes)
            rodar_detetives(tg, vst, a.fontes, automatico=True)
            if n:
                print(f"[vigia] {n} aviso(s) enviados")
            save_json(a.state, vst)
            prox_check = time.monotonic() + 240
        ups = tg.get_updates(offset=vst.get("last_update_id", 0) + 1 if vst.get("last_update_id") else None,
                             timeout=min(20, restante - 2))
        for u in ups:
            vst["last_update_id"] = max(vst.get("last_update_id", 0), int(u.get("update_id", 0)))
            try:
                tratar(tg, vst, u, fontes)
            except Exception as e:
                print(f"[vigia] erro ao tratar update: {e}")
        if DET_PEDIDOS:
            rodar_detetives(tg, vst, a.fontes, automatico=False)
            save_json(a.state, vst)
        if tg._precisa_menu:  # menu sempre por ultimo em cada grupo que recebeu mensagem
            tg.fechar_menu()
            vst["menu_ids"] = dict(tg.menu_ids)
            save_json(a.state, vst)
        elif ups:
            save_json(a.state, vst)
    tg.fechar_menu()
    vst["menu_ids"] = dict(tg.menu_ids)
    save_json(a.state, vst)
    return 0


if __name__ == "__main__":
    sys.exit(main())
