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

OWNER_ID = 551453458
STOP = set("""a o as os um uma uns umas de do da dos das em no na nos nas por para pra com sem sobre ao aos que e eh ou
se foi vai vao ser ter tem teve tera esta estao era sao mais muito tambem isso isto esse essa esses essas verdade
mentira certeza real sera sera ha havera sera quando onde como qual quais quem entao ja nao sim""".split())
CIDADES = ["junqueiropolis", "dracena", "tupi paulista", "irapuru", "adamantina", "panorama", "pacaembu", "ouro verde",
           "santa mercedes", "nova guataporanga", "paulicéia", "paulicea", "presidente prudente", "lucelia", "flora rica"]

def acoes_resultado(ch: Dict[str, Any], frase: str) -> Dict[str, Any]:
    """Botoes embaixo da resposta: vigiar o mesmo assunto com 1 toque, ou verificar outra coisa."""
    h = hashlib.sha1(frase.encode("utf-8")).hexdigest()[:8]
    ult = ch.setdefault("ultimos", {})
    ult[h] = frase[:200]
    for k in list(ult)[:-20]:
        ult.pop(k, None)
    return {"inline_keyboard": [[{"text": "👀 Vigiar esse assunto", "callback_data": f"v:vg:{h}"},
                                 {"text": "🔍 Verificar outra", "callback_data": "v:verificar"}],
                                [{"text": "📋 Meus vigias", "callback_data": "v:lista"}]]}


MENU = {"inline_keyboard": [[{"text": "🔍 Verificar", "callback_data": "v:verificar"},
                             {"text": "👀 Vigiar", "callback_data": "v:vigiar"}],
                            [{"text": "📋 O que estou vigiando", "callback_data": "v:lista"}]]}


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


# ---------------------------------------------------------------- verificar
def verificar(frase: str, fontes: List[Dict[str, str]]) -> str:
    frase = frase.strip()
    if re.match(r"https?://", frase):
        return verificar_link(frase)
    pal = palavras(frase)
    if not pal:
        return "Não entendi o que verificar. Escreva uma frase, por exemplo: <i>concurso na prefeitura de Dracena</i>."
    achados = [f for f in fontes if casa(pal, f["texto"])]
    oficiais = [f for f in achados if f["oficial"]]
    imprensa = [f for f in achados if not f["oficial"]]
    fontes_dist = {f["fonte"] for f in achados}
    agora = now_sp().strftime("%d/%m às %Hh%M")
    cab = f"<b>Verifiquei agora, {agora}:</b> <i>{esc(frase)}</i>\n\n"
    if oficiais:
        nota = "✅ <b>CONFIRMADO em fonte oficial.</b>"
    elif len(fontes_dist) >= 2:
        nota = "🟡 <b>Dois ou mais portais falam disso, mas não achei fonte oficial.</b> Confie com cuidado."
    elif imprensa:
        nota = "🟠 <b>Só uma página falou.</b> Não dá para confirmar."
    else:
        return (cab + "❌ <b>Não achei nada nas fontes que eu acompanho</b> (Diário, prefeituras, Câmara, PNCP, INMET e "
                "imprensa regional).\nIsso <b>não prova que é mentira</b>: pode só não ter saído ainda nessas fontes.\n"
                "Quer que eu <b>vigie</b> esse assunto e avise quando sair? Toque em 👀 Vigiar.")
    achados.sort(key=lambda f: (not f["oficial"], _dias(f["data"]) if _dias(f["data"]) is not None else 9999))
    linhas = []
    for f in achados[:5]:
        d = _data_txt(f["data"])
        velho = " ⚠️ <i>notícia antiga</i>" if (_dias(f["data"]) or 0) > 30 else ""
        marca = "🏛️ Oficial" if f["oficial"] else "📰 Imprensa"
        linhas.append(f"• {marca} — {esc(f['fonte'])}{(' — ' + d) if d else ''}{velho}\n  {esc(f['titulo'][:160])}"
                      + (f"\n  {esc(limpar_link(f['link']))}" if f["link"] else ""))
    return cab + nota + "\n\n" + "\n".join(linhas)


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


def checar_vigias(tg: TelegramClient, vst: Dict[str, Any], fontes: List[Dict[str, str]]) -> int:
    enviados = 0
    for chat_id, ch in (vst.get("chats") or {}).items():
        if not ch.get("autorizado"):
            continue
        for v in ch.get("vigias", []):
            try:
                if v["termo"].startswith("http"):
                    sig = sig_pagina(v["termo"])
                    if v.get("sig") and v["sig"] != sig:
                        tg.send_message(chat_id, f"🔥 <b>MUDOU</b> a página que você vigia:\n{esc(v['termo'])}\n"
                                                 f"<i>Visto em {now_sp().strftime('%d/%m %H:%M')}.</i>")
                        enviados += 1
                    v["sig"] = sig
                    continue
                pal = palavras(v["termo"])
                novos = [f for f in fontes if casa(pal, f["texto"]) and (f["id"] or f["link"]) not in v["vistos"]]
                for f in novos[:3]:
                    v["vistos"].append(f["id"] or f["link"])
                    marca = "✅ Fonte oficial" if f["oficial"] else "📰 Imprensa (ainda sem fonte oficial)"
                    d = _data_txt(f["data"])
                    tg.send_message(chat_id, f"🔥 <b>SAIU:</b> <i>{esc(v['termo'])}</i>\n{marca} — {esc(f['fonte'])}"
                                             f"{(' — ' + d) if d else ''}\n{esc(f['titulo'][:200])}\n"
                                             f"{esc(limpar_link(f['link']))}")
                    enviados += 1
                for f in novos[3:]:
                    v["vistos"].append(f["id"] or f["link"])
                v["vistos"] = v["vistos"][-300:]
            except Exception as e:
                print(f"[vigia] erro em '{v.get('termo')}': {e}")
    return enviados


def novo_vigia(termo: str, fontes: List[Dict[str, str]]) -> Dict[str, Any]:
    """Cria o vigia marcando o que JA existe como visto: so avisa coisa nova daqui para frente."""
    v: Dict[str, Any] = {"termo": termo.strip(), "criado": now_sp().strftime("%d/%m %H:%M"), "vistos": []}
    if termo.startswith("http"):
        try:
            v["sig"] = sig_pagina(termo)
        except Exception:
            v["sig"] = ""
    else:
        pal = palavras(termo)
        v["vistos"] = [f["id"] or f["link"] for f in fontes if casa(pal, f["texto"])][-300:]
    return v


def markup_lista(ch: Dict[str, Any]) -> Dict[str, Any]:
    linhas = [[{"text": f"🛑 Parar: {v['termo'][:28]}", "callback_data": f"v:pp:{i}"}] for i, v in enumerate(ch.get("vigias", []))]
    return {"inline_keyboard": linhas[:10] + MENU["inline_keyboard"][:1]}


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

    if cb:
        if data.startswith("v:vg:"):
            frase = (ch.get("ultimos") or {}).get(data[5:])
            if not frase:
                tg.answer_callback_query(cb["id"], "Esse assunto saiu da memória, mande de novo.")
            elif any(v["termo"] == frase for v in ch["vigias"]):
                tg.answer_callback_query(cb["id"], "Já estou vigiando isso.")
            else:
                ch["vigias"].append(novo_vigia(frase, fontes))
                tg.answer_callback_query(cb["id"], "👀 Vigiando!")
                tg.send_message(chat_id, f"👀 Comecei a vigiar: <b>{esc(frase)}</b>\nSó aviso o que for <b>novo</b>, "
                                         "com fonte e data.", reply_markup=MENU)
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
    cmd, _, resto = texto.partition(" ")
    cmd = cmd.split("@")[0].lower()
    acao = ch["aguardando"].pop(str(uid), None)
    if cmd in ("/start", "/menu", "/ajuda"):
        tg.send_message(chat_id, "<b>Vigia JP</b>\n🔍 <b>Verificar</b>: pergunto nas fontes oficiais se algo é verdade.\n"
                                 "👀 <b>Vigiar</b>: fico de olho e aviso quando sair coisa nova.", reply_markup=MENU)
    elif cmd == "/verificar" or acao == "verificar" or (privado and not cmd.startswith("/") and not acao):
        alvo = resto if cmd == "/verificar" else texto
        if alvo.strip():
            tg.send_message(chat_id, verificar(alvo, fontes), reply_markup=acoes_resultado(ch, alvo.strip()))
        else:
            tg.send_message(chat_id, "Mande: /verificar sua frase.", reply_markup=MENU)
    elif cmd == "/vigiar" or acao == "vigiar":
        alvo = (resto if cmd == "/vigiar" else texto).strip()
        if not alvo:
            tg.send_message(chat_id, "Mande: /vigiar seu tema.")
        elif len(ch["vigias"]) >= 30:
            tg.send_message(chat_id, "Já são 30 vigias neste grupo. Pare algum com /parar.")
        else:
            ch["vigias"].append(novo_vigia(alvo, fontes))
            tg.send_message(chat_id, f"👀 Comecei a vigiar: <b>{esc(alvo)}</b>\nSó aviso o que for <b>novo</b> daqui para "
                                     "frente, com a fonte e a data.", reply_markup=MENU)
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


def atualizar_fontes(path_state: str) -> None:
    """Pega a versao mais nova do state.json que o Monitoramento JP publicou (sem mexer no que e nosso)."""
    try:
        subprocess.run(["git", "fetch", "-q", "origin", "main"], check=True, timeout=60)
        subprocess.run(["git", "checkout", "origin/main", "--", path_state], check=True, timeout=30)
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
    cfg = load_json(a.config, {}) or {}
    vst = load_json(a.state, {}) or {}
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
            if n:
                print(f"[vigia] {n} aviso(s) enviados")
            save_json(a.state, vst)
            prox_check = time.monotonic() + 300
        ups = tg.get_updates(offset=vst.get("last_update_id", 0) + 1 if vst.get("last_update_id") else None,
                             timeout=min(20, restante - 2))
        for u in ups:
            vst["last_update_id"] = max(vst.get("last_update_id", 0), int(u.get("update_id", 0)))
            try:
                tratar(tg, vst, u, fontes)
            except Exception as e:
                print(f"[vigia] erro ao tratar update: {e}")
        if ups:
            save_json(a.state, vst)
    save_json(a.state, vst)
    return 0


if __name__ == "__main__":
    sys.exit(main())
