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


def montar_boletim(state: Dict[str, Any], agora: datetime, horas: int = 24) -> str:
    """Texto do boletim falado: o que chegou na fila nas ultimas `horas` horas (so dados ja oficiais)."""
    limite = agora.replace(tzinfo=None) - timedelta(hours=horas)
    novos: List[Dict[str, Any]] = []
    for it in state.get("queue", {}).values():
        try:
            criado = datetime.strptime(str(it.get("created_at", ""))[:16], "%d/%m/%Y %H:%M")
        except Exception:
            continue
        if criado >= limite:
            novos.append(it)
    novos.sort(key=lambda x: (int(x.get("priority", 9)), x.get("created_at", "")))
    data_txt = f"{_DIAS[agora.weekday()]}, {agora.day} de {_MESES[agora.month - 1]}"
    partes = [f"Boletim Monitoramento J P. {data_txt}."]
    if not novos:
        partes.append(f"Nas últimas {horas} horas não chegou nenhum item novo das fontes oficiais.")
    else:
        partes.append(f"Nas últimas {horas} horas chegaram {len(novos)} itens novos das fontes oficiais.")
        for it in novos[:8]:
            etq = re.sub(r"\s*\|.*$", "", str(it.get("etiqueta", "")))
            titulo = re.sub(r"\s+", " ", str(it.get("titulo", ""))).strip()
            metade = titulo[: len(titulo) // 2].strip()
            if len(metade) > 30 and titulo.count(metade[:30]) > 1:  # titulo repetido pelo portal
                titulo = titulo[: titulo.find(metade[:30], 1)].strip()
            linha = f"{etq}: {titulo[:140]}."
            if it.get("valor_fmt"):
                linha += f" Valor: {it['valor_fmt']}"
                if it.get("valor_para"):
                    linha += f", para {it['valor_para']}"
                linha += "."
            partes.append(linha)
        if len(novos) > 8:
            partes.append(f"E mais {len(novos) - 8} itens no grupo.")
    pend = sum(1 for it in state.get("queue", {}).values()
               if it.get("status") in ("AGUARDANDO APROVAÇÃO", "AGUARDANDO EDIÇÃO"))
    partes.append(f"Na fila de aprovação: {pend} itens aguardando você.")
    partes.append("Todos os detalhes e links oficiais estão no grupo.")
    return "\n".join(partes)
