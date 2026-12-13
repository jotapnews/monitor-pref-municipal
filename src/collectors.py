import csv
import hashlib
import html
import io
import json
import re
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

TZ_SP = timezone(timedelta(hours=-3))
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 MonitoramentoJP/1.0"}


def now_sp() -> datetime:
    return datetime.now(TZ_SP)


def fmt_dt(dt: Optional[datetime] = None) -> str:
    return (dt or now_sp()).strftime("%d/%m/%Y %H:%M")


def make_id(prefix: str, key: str) -> str:
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]
    return f"{prefix}_{digest}"


def norm_text(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text.lower()).strip()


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


# ---------------------------------------------------------------------------
# ETIQUETA 3: ALERTA CIVIL (PRIORIDADE 1 — TOPO DA FILA)
# Só INMET oficial + instruções oficiais da Defesa Civil. Nunca rumor.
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
            if isinstance(riscos, list):
                riscos_txt = "; ".join(str(x).strip() for x in riscos[:2] if x)
            else:
                riscos_txt = str(riscos).strip()
            if isinstance(instrucoes, list):
                inst_txt = "; ".join(str(x).strip() for x in instrucoes[:2] if x)
            else:
                inst_txt = str(instrucoes).strip()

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
                "etiqueta": "ALERTA CIVIL",
                "tag_header": "🚨 ALERTA CIVIL — TOPO DA FILA",
                "titulo": f"{desc} ({cidades_str})",
                "resumo": "\n".join(resumo_lines),
                "fonte": "INMET / Defesa Civil (Alerta Oficial)",
                "link": f"https://alertas2.inmet.gov.br/{aviso_id}" if aviso_id else "https://alertas2.inmet.gov.br/",
                "data_dado": inicio,
                "aviso": "Alerta oficial de órgão competente. Sempre verificar atualização antes de publicar.",
            })
    return items


# ---------------------------------------------------------------------------
# ETIQUETA 1: DIÁRIO OFICIAL (Dracena e Junqueirópolis, sempre link oficial)
# ---------------------------------------------------------------------------
def collect_diario_oficial(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for cid_key, cidade in cfg.get("cidades", {}).items():
        url = cidade.get("diario_oficial_url")
        if not url:
            continue
        try:
            page = fetch_text(url, timeout=20)
        except Exception as e:
            print(f"[diario_oficial:{cid_key}] Erro: {e}")
            continue

        matches = re.findall(
            r'<a[^>]+href=["\']([^"\']*/portal/diario-oficial/ver/\d+[^"\']*)["\'][^>]*>(.*?)</a>',
            page,
            re.S | re.I,
        )
        seen_hrefs = set()
        found_for_city = 0
        for href, raw_inner in matches:
            full_link = abs_url(url, href)
            if full_link in seen_hrefs:
                continue
            text = clean_html(raw_inner)
            # Prefer the richer card link over bare "Ler online"
            if text.lower() == "ler online":
                continue
            seen_hrefs.add(full_link)
            item_id = make_id("do", f"{cid_key}:{full_link}")
            if item_id in state["seen_ids"]:
                found_for_city += 1
                if found_for_city >= 3:
                    break
                continue

            date_m = re.search(r"(\d{2}/\d{2}/\d{4}(?:\s+às\s+\d{2}h\d{2})?)", text)
            data_dado = date_m.group(1) if date_m else fmt_dt()
            ed_m = re.search(r"(Edição[^L]*?)(?:Ler online|Baixar|Postagem|$)", text, re.I)
            titulo = (ed_m.group(1).strip() if ed_m else text[:120]).strip(" -|")

            items.append({
                "id": item_id,
                "priority": 2,
                "etiqueta": f"DIÁRIO OFICIAL {cidade['sigla']}",
                "tag_header": f"📄 DIÁRIO OFICIAL {cidade['sigla']}",
                "titulo": f"{titulo} — {cidade['nome']}",
                "resumo": f"Nova edição publicada no Diário Oficial Eletrônico de {cidade['nome']}.",
                "fonte": f"Diário Oficial de {cidade['nome']} (Site Oficial)",
                "link": full_link,
                "data_dado": data_dado,
                "aviso": "",
            })
            found_for_city += 1
            if found_for_city >= 2:
                break
    return items


# ---------------------------------------------------------------------------
# ETIQUETA 2: PREFEITO JUNQ / VEREADORES JUNQ / PREFEITO DRACENA
# + ETIQUETA 6: NOTÍCIA RUIM (por palavra-chave, sempre PARA REVISAR)
# ---------------------------------------------------------------------------
def _extract_portal_news(portal_url: str, max_items: int = 8) -> List[Dict[str, str]]:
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
        # Remove prefixos repetidos de data/tempo relativo no início do título do card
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
    termos_pref_junq = [norm_text(t) for t in pv_cfg.get("termos_prefeito_junq", []) if t.strip()]
    termos_ver_junq = [norm_text(t) for t in pv_cfg.get("termos_vereadores_junq", []) if t.strip()]
    termos_pref_drac = [norm_text(t) for t in pv_cfg.get("termos_prefeito_dracena", []) if t.strip()]
    bad_keywords = [norm_text(k) for k in cfg.get("etiqueta_noticia_ruim", {}).get("palavras_chave", []) if k.strip()]

    # 1) Portais oficiais: Prefeitura Junq, Câmara Junq, Prefeitura Dracena
    sources = [
        ("pref_junq", "PREFEITO JUNQ", "Prefeitura de Junqueirópolis (Oficial)", cfg["cidades"]["junqueiropolis"].get("noticias_prefeitura_url"), termos_pref_junq, False),
        ("cm_junq", "VEREADORES JUNQ", "Câmara Municipal de Junqueirópolis (Oficial)", cfg["cidades"]["junqueiropolis"].get("noticias_camara_url"), termos_ver_junq, True),
        ("pref_drac", "PREFEITO DRACENA", "Prefeitura de Dracena (Oficial)", cfg["cidades"]["dracena"].get("noticias_prefeitura_url"), termos_pref_drac, False),
    ]

    for src_key, label, fonte_nome, url, termos, include_all_from_camara in sources:
        if not url:
            continue
        try:
            news_list = _extract_portal_news(url, max_items=2 if include_all_from_camara else 6)
        except Exception as e:
            print(f"[{src_key}] Erro: {e}")
            continue

        for n in news_list:
            nt = norm_text(n["titulo"])
            matched_bad = [k for k in bad_keywords if k in nt]
            matched_pv = include_all_from_camara or any(t in nt for t in termos)

            if matched_pv:
                item_id = make_id("pv", f"{src_key}:{n['link']}")
                if item_id not in state["seen_ids"]:
                    items.append({
                        "id": item_id,
                        "priority": 2,
                        "etiqueta": label,
                        "tag_header": f"🏛️ {label}",
                        "titulo": n["titulo"],
                        "resumo": f"Publicação oficial detectada em {fonte_nome}.",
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
                        "etiqueta": "NOTÍCIA RUIM — PARA REVISAR",
                        "tag_header": "⚠️ NOTÍCIA RUIM — PARA REVISAR",
                        "titulo": n["titulo"],
                        "resumo": f"Palavra-chave detectada: {', '.join(matched_bad[:3])}. Item enviado exclusivamente PARA REVISAR.",
                        "fonte": fonte_nome,
                        "link": n["link"],
                        "data_dado": n["data"],
                        "aviso": "PARA REVISAR — nunca publica sozinho.",
                    })

    # 2) Notícia ruim por palavra-chave (RSS de Dracena e Junqueirópolis)
    for city_key in ("junqueiropolis", "dracena"):
        city = cfg["cidades"][city_key]
        try:
            rss_items = _fetch_google_news_rss(f'"{city["nome"]}"', max_items=8)
        except Exception as e:
            print(f"[rss:{city_key}] Erro: {e}")
            continue

        for r in rss_items:
            nt = norm_text(r["titulo"])
            matched_bad = [k for k in bad_keywords if k in nt]
            if not matched_bad:
                continue
            item_id = make_id("nr", f"rss:{city_key}:{r['titulo']}")
            if item_id in state["seen_ids"]:
                continue
            items.append({
                "id": item_id,
                "priority": 2,
                "etiqueta": f"NOTÍCIA RUIM {city['sigla']} — PARA REVISAR",
                "tag_header": f"⚠️ NOTÍCIA RUIM {city['sigla']} — PARA REVISAR",
                "titulo": r["titulo"],
                "resumo": f"Palavra-chave: {', '.join(matched_bad[:3])}. Checar veracidade e fonte original — PARA REVISAR.",
                "fonte": f"{r['fonte']} (via RSS)",
                "link": r["link"],
                "data_dado": r["data"],
                "aviso": "PARA REVISAR — nunca publica sozinho.",
            })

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

        # Look specifically at slots 30–60 min ahead (~40 min window)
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
                    "tag_header": f"🌧️ CHUVA CHEGANDO — {cidade['sigla']}",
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
                    "tag_header": f"💨 VENTO CHEGANDO — {cidade['sigla']}",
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
# ETIQUETA 7: COVID NA ALTA PAULISTA
# Só dado oficial de saúde (SEADE / SES-SP). Só fala "aumento" quando o número
# oficial subir. Sempre com data do dado. Nunca "surto" por rumor.
# ---------------------------------------------------------------------------
def collect_covid_alta_paulista(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    covid_cfg = cfg.get("etiqueta_covid", {})
    csv_url = covid_cfg.get("seade_csv_url")
    cidades_alvo = set(covid_cfg.get("municipios_alta_paulista", []))
    if not csv_url or not cidades_alvo:
        return items

    cache = state.setdefault("covid_cache", {})
    try:
        head_req = urllib.request.Request(csv_url, headers=HEADERS, method="HEAD")
        with urllib.request.urlopen(head_req, timeout=15) as hr:
            last_mod = hr.headers.get("Last-Modified", "") or ""
            etag = hr.headers.get("ETag", "") or ""
        if last_mod and last_mod == cache.get("last_modified") and cache.get("last_date"):
            # Sem atualização nova no repositório oficial da SEADE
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
        "tag_header": "🩺 COVID NA ALTA PAULISTA",
        "titulo": f"Boletim oficial SEADE/SES-SP ({latest_date})",
        "resumo": f"{tendencia}\nMunicípios com registro: {detalhes}",
        "fonte": "Fundação SEADE / Secretaria de Estado da Saúde de SP (Dados Oficiais)",
        "link": "https://repositorio.seade.gov.br/dataset/covid-19-semanal",
        "data_dado": latest_date,
        "aviso": "Dados oficiais de saúde podem ter atraso de notificação.",
    })
    return items


def collect_all(cfg: Dict[str, Any], state: Dict[str, Any]) -> List[Dict[str, Any]]:
    collected: List[Dict[str, Any]] = []
    # 1) Alerta Civil SEMPRE primeiro (prioridade 1 = topo da fila)
    collected.extend(collect_alerta_civil(cfg, state))
    collected.extend(collect_diario_oficial(cfg, state))
    collected.extend(collect_prefeito_vereadores_e_noticia_ruim(cfg, state))
    collected.extend(collect_chuva_e_vento(cfg, state))
    collected.extend(collect_covid_alta_paulista(cfg, state))
    # Ordenar garantindo Alerta Civil (priority 1) sempre no topo
    collected.sort(key=lambda x: (int(x.get("priority", 9)), x.get("id", "")))
    return collected
