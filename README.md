# gate-mcp

MCP (Model Context Protocol) wrapper around the [`sms-gateway`](https://github.com/vvshakirov/sms-gateway) FastAPI service. Exposes 14 tools for GSM-modem-driven SMS, voice calls, USSD, OTP capture, voice-call recording with Whisper transcription, and full LLM-driven IVR navigation — all reachable from any MCP-compatible client (Claude Code, OpenClaw agents, etc.).

The actual telephony stack runs as a FastAPI service on the host with the modem (default `192.168.1.110:8080`). This MCP server is a thin Python wrapper that translates MCP tool calls into HTTP requests against that service.

## Tools

| Tool | What it does |
| ---- | ------------ |
| `gate_health` | Liveness check: modem state, registered notifiers, polling intervals |
| `gate_send_sms(phone, text)` | Send SMS via ModemManager |
| `gate_inbox(limit)` | Recent received SMS (with auto-extracted OTP) |
| `gate_outbox(limit)` | Recent sent SMS with delivery status |
| `gate_calls(limit)` | Recent incoming call events (auto-answer mode) |
| `gate_otp_latest(sender, max_age_sec)` | Pull last OTP from a given sender (substring match) |
| `gate_check_balance` / `gate_check_quota` | USSD self-care queries |
| `gate_voice_call(phone, text, voice)` | Place a one-shot outgoing call: dial → speak Piper TTS → hang up |
| `gate_list_voices` | List installed Piper voices on the gateway |
| `gate_listen(phone, text?, dtmf?, transcribe=True, ...)` | Dial → optional prompt → optional DTMF → record with VAD → optional Whisper transcript |
| `gate_dtmf(digits)` | Send DTMF digits on a manually-managed call |
| `gate_transcribe(wav_path, language)` | Run faster-whisper on any WAV on the gateway host |
| `gate_voice_probe(phone, text?, listen_seconds, ...)` | Research-grade dial with full wallclock timeline + audio analysis |
| `gate_ivr(phone, goal, model, ...)` | LLM-driven IVR navigation — dial, listen, transcribe, ask LLM, act (DTMF/say/wait/hangup), repeat to goal |

## Install

```bash
git clone https://github.com/vvshakirov/sms-gw-mcp
cd sms-gw-mcp
pip install -r requirements.txt
```

Wire into OpenClaw — add to `~/.openclaw/openclaw.json`:

```json
{
  "mcp": {
    "servers": {
      "gate": {
        "command": "python",
        "args": ["/path/to/sms-gw-mcp/mcp_server.py"],
        "env": {
          "PYTHONUNBUFFERED": "1",
          "NO_PROXY": "*"
        }
      }
    }
  }
}
```

OpenClaw hot-reloads `mcp.servers.*` changes — no gateway restart needed.

Wire into Claude Code — add to `~/.claude.json`:

```json
{
  "mcpServers": {
    "gate": {
      "command": "python",
      "args": ["/path/to/sms-gw-mcp/mcp_server.py"],
      "env": {
        "PYTHONUNBUFFERED": "1",
        "NO_PROXY": "*"
      }
    }
  }
}
```

Claude Code reads `mcpServers` only at startup — restart the CLI after editing.

## Configuration

The MCP server has one configurable env var:

```text
GATE_BASE_URL     default http://192.168.1.110:8080
```

Override if the FastAPI service runs on a different host/port.

## Example end-to-end IVR-buster

```python
# Reach a human operator at VTB bank
result = gate_ivr(
    phone="88001002424",
    goal="соединиться с живым оператором ВТБ",
    max_turns=10,
    model="copilot:claude-haiku-4.5",   # or "qwen3:30b-a3b" for local Ollama
    voice="irina",
    extra_system="Это IVR ВТБ (Лео). Voice-first. На запрос «оператор» Лео отговорит — выбери конкретную тему «разблокировка карты», после drill-down снова попроси оператора. КОГДА УСЛЫШИШЬ ЖИВОГО — hangup."
)
```

Tested live on Sber 900 (anti-escalation IVR — bot detects deflection and exits gracefully) and ВТБ 8 800 100 24 24 (reaches live operator in 7-8 turns / ~140 s and auto-hangs-up).

## See also

- [`vvshakirov/sms-gateway`](https://github.com/vvshakirov/sms-gateway) — the FastAPI service this MCP wraps. README there has full hardware setup notes (Quectel EM12-G, Piper TTS install, Whisper STT install, recordings dir).
- [Model Context Protocol](https://modelcontextprotocol.io/) — Anthropic's MCP spec.
