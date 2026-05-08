"""MCP сервер для GSM-шлюза (sms-gw) на 192.168.1.110:8080.

Один сервис на хосте 192.168.1.110, экспонирующий через FastAPI:
- голосовые звонки (Quectel EM12-G + Piper Irina TTS)
- отправку и приём SMS через ModemManager
- USSD-запросы баланса/квоты
- хранилище OTP для DirectBank-подобных хуков

Подробности железа и пайплайна: ~/sms-gw-README.md на самой машине .110.
"""

from __future__ import annotations

import json
import os
from typing import Optional

import httpx
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("gate")

BASE_URL = os.getenv("GATE_BASE_URL", "http://192.168.1.110:8080")


def _json(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def _client(timeout: float = 30) -> httpx.Client:
    return httpx.Client(base_url=BASE_URL, timeout=timeout, trust_env=False)


@mcp.tool()
def gate_voice_call(phone: str, text: str, voice: str = "irina") -> str:
    """Позвонить по телефону и проиграть TTS-сообщение голосом Piper.

    phone: телефон в формате +7XXXXXXXXXX или 8XXXXXXXXXX (нормализуется на сервере).
    text:  текст для произнесения (русский, до 500 символов).
    voice: 'irina' (жен.) | 'denis' | 'dmitri' | 'ruslan' (муж., default=irina).

    Эндпоинт сам ждёт connect (≤30с), играет WAV в hw:1,0, кладёт трубку.
    Возвращает {phone, voice, connected, played, error?, detail{atd,clcc,text}}.
    """
    try:
        with _client(timeout=120) as c:
            r = c.post("/calls/dial", json={"phone": phone, "text": text, "voice": voice})
            r.raise_for_status()
            return _json(r.json())
    except httpx.HTTPStatusError as e:
        return f"Ошибка HTTP {e.response.status_code}: {e.response.text[:300]}"
    except Exception as e:
        return f"Ошибка gate_voice_call: {e}"


@mcp.tool()
def gate_list_voices() -> str:
    """Список установленных Piper-голосов на шлюзе и текущий default."""
    try:
        with _client(timeout=10) as c:
            r = c.get("/calls/voices")
            r.raise_for_status()
            return _json(r.json())
    except Exception as e:
        return f"Ошибка gate_list_voices: {e}"


@mcp.tool()
def gate_listen(
    phone: str,
    text: Optional[str] = None,
    voice: str = "irina",
    dtmf: Optional[str] = None,
    silence_threshold_rms: float = 0.01,
    silence_duration_sec: float = 2.0,
    max_listen_sec: int = 30,
    connect_timeout: int = 30,
    transcribe: bool = True,
) -> str:
    """Звонок с VAD-детектором тишины и автоматической расшифровкой через Whisper.

    Сценарий: дозваниваемся на phone → опционально проигрываем text (TTS)
    или нажимаем dtmf → запускаем запись с детектором тишины → когда callee
    замолчал на silence_duration_sec, ATH автоматически. transcribe=True
    прогоняет WAV через faster-whisper-small (русский, ~RTF 0.27).

    Возвращает {timeline, audio, speech_segments, stop_reason, wav_path,
    transcript:{text, segments, language, rtf}}.

    Используется как primitive для IVR-обхода: спросить → дослушать → решить
    что нажимать или говорить дальше.
    """
    body: dict = {
        "phone": phone,
        "voice": voice,
        "silence_threshold_rms": silence_threshold_rms,
        "silence_duration_sec": silence_duration_sec,
        "max_listen_sec": max_listen_sec,
        "connect_timeout": connect_timeout,
        "transcribe": transcribe,
    }
    if text: body["text"] = text
    if dtmf: body["dtmf"] = dtmf
    try:
        with _client(timeout=240) as c:
            r = c.post("/calls/listen", json=body)
            r.raise_for_status()
            return _json(r.json())
    except httpx.HTTPStatusError as e:
        return f"HTTP {e.response.status_code}: {e.response.text[:300]}"
    except Exception as e:
        return f"Ошибка gate_listen: {e}"


@mcp.tool()
def gate_dtmf(digits: str) -> str:
    """Нажать DTMF-цифры на текущем активном звонке (AT+VTS=\"X\" по каждой).

    Допустимы 0-9, *, #, ABCD. Используй между вызовами /calls/listen внутри
    одной сессии (когда сделаем stateful API). Сейчас только в составе
    gate_listen(dtmf=...) или после ручного gate_voice_call.
    """
    safe = "".join(c for c in digits if c in "0123456789*#ABCD")
    if not safe:
        return "Ошибка: нет валидных DTMF символов"
    try:
        with _client(timeout=30) as c:
            r = c.post("/calls/dtmf", params={"digits": safe})
            r.raise_for_status()
            return _json(r.json())
    except Exception as e:
        return f"Ошибка gate_dtmf: {e}"


@mcp.tool()
def gate_transcribe(wav_path: str, language: str = "ru") -> str:
    """Прогнать произвольный WAV через faster-whisper. wav_path должен быть
    абсолютным путём на хосте 192.168.1.110 (например, /var/lib/sms-gw/recordings/...).
    Returns {language, language_prob, duration_sec, transcribe_sec, rtf,
    segments:[{start,end,text}], text}."""
    try:
        with _client(timeout=120) as c:
            r = c.post("/calls/transcribe", json={"wav_path": wav_path, "language": language})
            r.raise_for_status()
            return _json(r.json())
    except httpx.HTTPStatusError as e:
        return f"HTTP {e.response.status_code}: {e.response.text[:300]}"
    except Exception as e:
        return f"Ошибка gate_transcribe: {e}"


@mcp.tool()
def gate_ivr(
    phone: str,
    goal: str,
    max_turns: int = 10,
    model: str = "copilot:claude-haiku-4.5",
    voice: str = "irina",
    extra_system: Optional[str] = None,
) -> str:
    """LLM-driven IVR navigation. Звонит, слушает (Whisper), решает (LLM),
    действует (DTMF/voice), повторяет до достижения цели или max_turns.

    phone: куда звонить (короткие коды типа '900' допустимы).
    goal:  цель на русском (например: 'соединиться с живым оператором',
           'узнать график работы офисов в моём районе').
    model: backend для решений:
        - 'copilot:claude-haiku-4.5'  — БЫСТРО (~2с/decision), отлично держит русский и инструкции (default)
        - 'copilot:claude-sonnet-4.6' — умнее но дороже
        - 'qwen3:30b-a3b'             — Ollama на .175, бесплатно но медленнее (~5-10c)
        - 'huihui_ai/qwen3-abliterated:35b' — uncensored, для prank-сценариев
        - 'gpt-oss:20b'               — Ollama, средний баланс
    voice: голос для TTS-реплик (irina|denis|dmitri|ruslan).
    extra_system: дополнительные инструкции к base IVR_SYSTEM_PROMPT.

    Возвращает {session_id, final_action, log:[{event|turn|ivr_says|llm_raw|decision|executed}]}.
    """
    body: dict = {
        "phone": phone,
        "goal": goal,
        "max_turns": max_turns,
        "model": model,
        "voice": voice,
    }
    if extra_system: body["extra_system"] = extra_system
    try:
        with _client(timeout=600) as c:
            r = c.post("/calls/ivr", json=body)
            r.raise_for_status()
            return _json(r.json())
    except httpx.HTTPStatusError as e:
        return f"HTTP {e.response.status_code}: {e.response.text[:300]}"
    except Exception as e:
        return f"Ошибка gate_ivr: {e}"


@mcp.tool()
def gate_voice_probe(
    phone: str,
    text: Optional[str] = None,
    voice: str = "irina",
    listen_seconds: int = 20,
    connect_timeout: int = 30,
) -> str:
    """Лабораторный звонок с полным таймлайном wallclock + анализ записи.

    Используется для R&D, замера задержек dial→connect, connect→PCM, для
    кросс-модемной калибровки (.110 ↔ rpisaransk2). Возвращает таймлайн
    {t_request, t_atd_sent, t_clcc_alerting, t_clcc_active, t_clcc_drop,
    t_ath_sent, t_arec_end, ...} и анализ wav (first_audio_sec, last_audio_sec,
    peak_rms). WAV сохраняется в /tmp/probe-*.wav на хосте 110 — забирай через
    SCP при необходимости.

    text=None → не играть TTS, только слушать линию (полезно если другая
    сторона сама что-то говорит — IVR, автоответчик, человек).
    """
    try:
        body = {
            "phone": phone,
            "voice": voice,
            "listen_seconds": listen_seconds,
            "connect_timeout": connect_timeout,
        }
        if text: body["text"] = text
        with _client(timeout=180) as c:
            r = c.post("/calls/probe", json=body)
            r.raise_for_status()
            return _json(r.json())
    except httpx.HTTPStatusError as e:
        return f"HTTP {e.response.status_code}: {e.response.text[:300]}"
    except Exception as e:
        return f"Ошибка gate_voice_probe: {e}"


@mcp.tool()
def gate_send_sms(phone: str, text: str) -> str:
    """Отправить SMS на номер. Текст до 1600 символов (длинные авто-разбиваются модемом).

    Возвращает {id, status} где status='queued', 'sent' или 'failed'.
    Реальное состояние смотри потом через gate_outbox.
    """
    try:
        with _client() as c:
            r = c.post("/send", json={"to": phone, "text": text})
            r.raise_for_status()
            return _json(r.json())
    except httpx.HTTPStatusError as e:
        return f"Ошибка HTTP {e.response.status_code}: {e.response.text[:300]}"
    except Exception as e:
        return f"Ошибка gate_send_sms: {e}"


@mcp.tool()
def gate_inbox(limit: int = 20) -> str:
    """Последние входящие SMS (новые первыми)."""
    try:
        with _client() as c:
            r = c.get("/messages/in", params={"limit": limit})
            r.raise_for_status()
            return _json(r.json())
    except Exception as e:
        return f"Ошибка gate_inbox: {e}"


@mcp.tool()
def gate_outbox(limit: int = 20) -> str:
    """Последние исходящие SMS со статусами sent/failed."""
    try:
        with _client() as c:
            r = c.get("/messages/out", params={"limit": limit})
            r.raise_for_status()
            return _json(r.json())
    except Exception as e:
        return f"Ошибка gate_outbox: {e}"


@mcp.tool()
def gate_calls(limit: int = 20) -> str:
    """Последние входящие звонки (которые поймал auto-answer + AT-loop)."""
    try:
        with _client() as c:
            r = c.get("/calls", params={"limit": limit})
            r.raise_for_status()
            return _json(r.json())
    except Exception as e:
        return f"Ошибка gate_calls: {e}"


@mcp.tool()
def gate_check_balance(notify: bool = False) -> str:
    """USSD-запрос баланса (по умолчанию *110*03#).

    notify=True — параллельно отправит результат в Telegram (TG_CHAT_ID из env).
    """
    try:
        with _client(timeout=60) as c:
            r = c.post("/balance/check", params={"notify": notify})
            r.raise_for_status()
            return _json(r.json())
    except Exception as e:
        return f"Ошибка gate_check_balance: {e}"


@mcp.tool()
def gate_check_quota(notify: bool = False) -> str:
    """USSD-запрос остатка пакетов (по умолчанию *102*1#)."""
    try:
        with _client(timeout=60) as c:
            r = c.post("/quota/check", params={"notify": notify})
            r.raise_for_status()
            return _json(r.json())
    except Exception as e:
        return f"Ошибка gate_check_quota: {e}"


@mcp.tool()
def gate_otp_latest(sender: str, max_age_sec: int = 120, consume: bool = False) -> str:
    """Последний OTP-код от заданного отправителя (substring matching, case-insensitive).

    sender: from_number или sender id ('OzonFinance', 'sber', '+79991234567').
    max_age_sec: возраст сообщения в секундах (1..3600).
    consume: True — пометить как доставленный, чтобы тот же OTP не вернулся повторно.

    Возвращает {otp, match} либо {otp: null, match: null}.
    """
    try:
        with _client() as c:
            r = c.get("/otp/latest", params={
                "sender": sender,
                "max_age_sec": max_age_sec,
                "consume": consume,
            })
            r.raise_for_status()
            return _json(r.json())
    except Exception as e:
        return f"Ошибка gate_otp_latest: {e}"


@mcp.tool()
def gate_health() -> str:
    """Состояние шлюза: модем, поллеры, нотификаторы."""
    try:
        with _client(timeout=10) as c:
            r = c.get("/health")
            r.raise_for_status()
            return _json(r.json())
    except Exception as e:
        return f"Ошибка gate_health: {e}"


if __name__ == "__main__":
    mcp.run()
