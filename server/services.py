"""
services.py: the outside services that Video Studio can use, and the one owner of their keys.

A service does a job faster than this computer can do it (Deepgram transcribes a 2-minute clip in 2 s; the local Whisper
took 684 s on an M1 Pro under load, proof/speed.json). The person connects a service once with its key.

Where a key lives, in this order:
1. The environment variable of the service (DEEPGRAM_API_KEY, ASSEMBLYAI_API_KEY): for a person who already keeps keys
   there.
2. The macOS Keychain (the login keychain, service "Video Studio", account = the service id), through the keyring
   package. The key is encrypted at rest, it stays when Video Studio is installed again, and Keychain Access shows it
   and can delete it. No key is written to a file of Video Studio, and no tool result holds a key.
3. A key command: "key_command" in ~/.video-studio/config.json, a list of words with {env} in one of them. Video
   Studio runs it and reads the key from its output, as git reads a credential helper and the AWS CLI reads
   credential_process. For a server that runs over ssh, where the login keychain is locked ("User interaction is not
   allowed"), the command reads the person's own store of keys.

The choice of transcriber is in <STUDIO_ROOT>/config.json, "transcriber": "auto" (the default), a service id, or
"local". "auto" takes the first connected service of TRANSCRIBERS, else the local Whisper.
"""
from __future__ import annotations

import json
import os
from typing import Callable, Dict, List, Literal, Optional, get_args

from pydantic import BaseModel, Field

ServiceId = Literal["deepgram", "assemblyai", "elevenlabs"]
TranscriberId = Literal["deepgram", "assemblyai", "elevenlabs", "local"]
Choice = Literal["auto", "deepgram", "assemblyai", "elevenlabs", "local"]
# The jobs that a key can take off the person's computer: the slow steps, measured on her 31-minute episode on two
# cameras (proof/speed.json). words: transcription and who speaks when (local 267 s for the speakers alone, Whisper
# minutes more). cleanup: noise and room taken out of each mic (local 186 s, and only where DeepFilterNet is installed).
Job = Literal["words", "cleanup"]
CleanerId = Literal["elevenlabs", "local", "none"]
CleanerChoice = Literal["auto", "elevenlabs", "local", "off"]
KeySource = Literal["environment", "keychain", "command", "none"]
SERVICE_IDS: List[str] = list(get_args(ServiceId))
KEYCHAIN = "Video Studio"


class Service(BaseModel):
    id: ServiceId
    name: str
    does: str = Field(description="what the service does for the person, in one sentence")
    key_page: str = Field(description="the page where the person makes a key")
    env: str = Field(description="the environment variable that holds a key, read before the Keychain")
    jobs: List[Job] = Field(description="the jobs this service does for the studio")


SERVICES: Dict[str, Service] = {
    "deepgram": Service(id="deepgram", name="Deepgram",
                        does="Transcribes the words, the ums and who speaks, in seconds.",
                        key_page="https://console.deepgram.com/", env="DEEPGRAM_API_KEY", jobs=["words"]),
    "elevenlabs": Service(id="elevenlabs", name="ElevenLabs",
                          does="Cleans noise and room sound out of each mic in about a minute, and transcribes.",
                          key_page="https://elevenlabs.io/app/settings/api-keys", env="ELEVENLABS_API_KEY", jobs=["cleanup", "words"]),
    "assemblyai": Service(id="assemblyai", name="AssemblyAI",
                          does="Transcribes the words and finds who speaks, in about a minute.",
                          key_page="https://www.assemblyai.com/dashboard/api-keys", env="ASSEMBLYAI_API_KEY", jobs=["words"]),
}
# The order in which "auto" picks a service for a job: the fastest first.
TRANSCRIBERS: List[str] = ["deepgram", "elevenlabs", "assemblyai"]
CLEANERS: List[str] = ["elevenlabs"]


class ServiceError(Exception):
    """A typed refusal: the person reads the message."""


def _root() -> str:
    return os.environ.get("STUDIO_ROOT", os.path.expanduser("~/.video-studio"))


def _service(sid: str) -> Service:
    if sid not in SERVICES:
        raise ServiceError(f"no service {sid!r}: the services are {', '.join(SERVICE_IDS)}")
    return SERVICES[sid]


# ------------------------------------------------------------------ keys

def _keyring():
    import keyring
    return keyring


def _from_keychain(sid: str) -> Optional[str]:
    try:
        got = _keyring().get_password(KEYCHAIN, sid)
    except Exception:  # no usable keychain (a server on Linux, a locked keychain over ssh)
        return None
    return got.strip() if got and got.strip() else None


# The answers of the key command, by environment variable, with the time of each: the command can take a second
# (it starts a runtime), and the studio asks for the transcriber at each step. An answer counts for KEY_COMMAND_TTL.
_COMMAND_KEYS: Dict[str, tuple] = {}
KEY_COMMAND_TTL = 600.0


def _read_config(path: str) -> Dict:
    try:
        with open(path) as f:
            got = json.load(f)
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def _bootstrap_config() -> Dict:
    """~/.video-studio/config.json: the settings of the machine (host, storage, key_command)."""
    return _read_config(os.path.expanduser("~/.video-studio/config.json"))


def _from_command(env: str) -> Optional[str]:
    import subprocess
    import time
    cmd = _bootstrap_config().get("key_command")
    if not (isinstance(cmd, list) and cmd and all(isinstance(w, str) for w in cmd)):
        return None
    kept = _COMMAND_KEYS.get(env)
    if kept is not None and time.time() - kept[1] < KEY_COMMAND_TTL:
        return kept[0]
    try:
        out = subprocess.run([w.replace("{env}", env) for w in cmd], capture_output=True, text=True, timeout=30,
                             stdin=subprocess.DEVNULL)
        got = out.stdout.strip().splitlines()[-1].strip() if out.returncode == 0 and out.stdout.strip() else None
    except (OSError, subprocess.TimeoutExpired):
        got = None
    _COMMAND_KEYS[env] = (got or None, time.time())
    return got or None


def _found(sid: str) -> tuple:
    """(key, where) for a service: the environment, the Keychain, the key command, or (None, "none")."""
    s = _service(sid)
    if os.environ.get(s.env, "").strip():
        return os.environ[s.env].strip(), "environment"
    k = _from_keychain(sid)
    if k:
        return k, "keychain"
    k = _from_command(s.env)
    return (k, "command") if k else (None, "none")


def key(sid: str) -> Optional[str]:
    """The key of a service, or None when the service is not connected."""
    return _found(sid)[0]


def source(sid: str) -> KeySource:
    return _found(sid)[1]


def _check_deepgram(k: str) -> None:
    from deepgram import DeepgramClient
    from deepgram.core.api_error import ApiError
    try:
        DeepgramClient(api_key=k).manage.v1.projects.list(request_options={"timeout_in_seconds": 20, "max_retries": 1})
    except ApiError as e:
        if e.status_code in (401, 403):
            raise ServiceError("Deepgram refused this key. Copy the whole key from console.deepgram.com and try again.") from None
        raise ServiceError(f"Deepgram answered {e.status_code}. Try again in a minute.") from None


def _check_assemblyai(k: str) -> None:
    import assemblyai as aai
    try:
        aai.Transcriber(api_key=k).list_transcripts(aai.ListTranscriptParameters(limit=1))
    except aai.AssemblyAIError as e:
        if getattr(e, "status_code", None) in (401, 403):
            raise ServiceError("AssemblyAI refused this key. Copy the whole key from your AssemblyAI dashboard and try again.") from None
        raise ServiceError(f"AssemblyAI answered {getattr(e, 'status_code', None) or 'with an error'}. Try again in a minute.") from None


def _check_elevenlabs(k: str) -> None:
    from elevenlabs.client import ElevenLabs
    from elevenlabs.core.api_error import ApiError
    try:
        ElevenLabs(api_key=k).user.get(request_options={"timeout_in_seconds": 20, "max_retries": 1})
    except ApiError as e:
        if e.status_code in (401, 403):
            raise ServiceError("ElevenLabs refused this key. Copy the whole key from elevenlabs.io and try again.") from None
        raise ServiceError(f"ElevenLabs answered {e.status_code}. Try again in a minute.") from None


# One cheap call that needs a valid key, for each service. A test puts a stand-in in place.
CHECKS: Dict[str, Callable[[str], None]] = {"deepgram": _check_deepgram, "assemblyai": _check_assemblyai, "elevenlabs": _check_elevenlabs}


def check(sid: str, k: str) -> None:
    """Raise ServiceError with the reason when the service refuses the key."""
    _service(sid)
    if not k or not k.strip():
        raise ServiceError("The key is empty. Paste the key, then press Connect.")
    try:
        CHECKS[sid](k.strip())
    except ServiceError:
        raise
    except Exception as e:  # no network, a timeout: the key is not saved, and the person can try again
        raise ServiceError(f"Could not reach {SERVICES[sid].name} ({type(e).__name__}). Check the internet connection and try again.") from None


def save(sid: str, k: str) -> None:
    """Check the key with the service, then keep it in the Keychain. A refused key is not kept."""
    check(sid, k)
    try:
        _keyring().set_password(KEYCHAIN, sid, k.strip())
    except Exception as e:
        raise ServiceError(f"The Keychain did not keep the key ({type(e).__name__}). Unlock the login keychain and try again.") from None


def forget(sid: str) -> bool:
    """Delete the key of a service from the Keychain. True when there was one. A key in the environment stays."""
    _service(sid)
    try:
        if _keyring().get_password(KEYCHAIN, sid) is None:
            return False
        _keyring().delete_password(KEYCHAIN, sid)
        return True
    except Exception:
        return False


# ------------------------------------------------------------------ the choice of transcriber

def _config_path() -> str:
    return os.path.join(_root(), "config.json")


def _config() -> Dict:
    try:
        with open(_config_path()) as f:
            got = json.load(f)
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def choice() -> Choice:
    c = _config().get("transcriber", "auto")
    return c if c in get_args(Choice) else "auto"


def set_choice(c: str) -> None:
    if c not in get_args(Choice):
        raise ServiceError(f"the transcriber must be one of {', '.join(get_args(Choice))}, got {c!r}")
    conf = _config()
    conf["transcriber"] = c
    os.makedirs(_root(), exist_ok=True)
    tmp = _config_path() + ".tmp"
    with open(tmp, "w") as f:
        json.dump(conf, f, indent=1)
    os.replace(tmp, _config_path())


def cleaner_choice() -> CleanerChoice:
    c = _config().get("cleaner", "auto")
    return c if c in get_args(CleanerChoice) else "auto"


def set_cleaner_choice(c: str) -> None:
    if c not in get_args(CleanerChoice):
        raise ServiceError(f"the sound cleanup must be one of {', '.join(get_args(CleanerChoice))}, got {c!r}")
    conf = _config()
    conf["cleaner"] = c
    os.makedirs(_root(), exist_ok=True)
    tmp = _config_path() + ".tmp"
    with open(tmp, "w") as f:
        json.dump(conf, f, indent=1)
    os.replace(tmp, _config_path())


def local_cleaner() -> bool:
    """True when the person's computer can clean the mics itself (DeepFilterNet's deep-filter is installed)."""
    import shutil
    return shutil.which("deep-filter") is not None or os.path.exists(os.path.expanduser("~/.snappy-skills/bin/deep-filter"))


def cleaner() -> CleanerId:
    """Who cleans the mics of a talk on several cameras now: a connected service first (auto), else the person's
    computer when it can, else nobody (the mics are mixed as they are)."""
    c = cleaner_choice()
    if c == "off":
        return "none"
    if c == "local":
        return "local" if local_cleaner() else "none"
    if c != "auto" and key(c):
        return c  # type: ignore[return-value]
    first = next((s for s in CLEANERS if key(s)), None)
    return first or ("local" if local_cleaner() else "none")  # type: ignore[return-value]


def transcriber() -> TranscriberId:
    """The transcriber to use now. A chosen service with no key falls back to auto, so a lost key never stops an import."""
    c = choice()
    if c == "local":
        return "local"
    if c != "auto" and key(c):
        return c  # type: ignore[return-value]
    return next((s for s in TRANSCRIBERS if key(s)), "local")  # type: ignore[return-value]


class ServiceRow(BaseModel):
    id: ServiceId
    name: str
    does: str
    jobs: List[Job] = []
    connected: bool
    key_in: KeySource = Field(description="where the key is: the environment variable, the macOS Keychain, or none")
    key_page: str
    env: str


class ServicesState(BaseModel):
    transcriber: TranscriberId = Field(description="the transcriber that the next import uses")
    choice: Choice = Field(description="what the person chose: auto takes the first connected service, else local")
    cleaner: CleanerId = Field("none", description="who cleans the mics of the next talk on cameras: a service, the person's computer, or none")
    cleaner_choice: CleanerChoice = "auto"
    services: List[ServiceRow]
    local_ready: Optional[bool] = Field(None, description="true when the local Whisper (1622 MB) is on this machine; null when not asked")
    where: str = Field("your computer", description="the machine that runs the studio, as the person names it: 'your computer', or its name when the studio runs on another machine (host in the config)")
    say: str = ""


def state(say: str = "") -> ServicesState:
    rows = []
    for sid in SERVICES:  # the order of SERVICES: the fastest first
        s = SERVICES[sid]
        src = source(sid)
        rows.append(ServiceRow(id=s.id, name=s.name, does=s.does, jobs=s.jobs, connected=src != "none", key_in=src, key_page=s.key_page, env=s.env))
    return ServicesState(transcriber=transcriber(), choice=choice(), cleaner=cleaner(), cleaner_choice=cleaner_choice(), services=rows, say=say)
