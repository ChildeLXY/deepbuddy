"""Private stdin/stdout transport for the 1.4.0 API. No additional network listener."""
import json
import os
import sys
import threading
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

root = Path(__file__).resolve().parents[2]
output = sys.stdout.buffer
import deepbuddy as db

native = json.loads((root / 'config.json').read_text('utf-8-sig')) if (root / 'config.json').exists() else {}
workspace = Path(native.get('workspace') or 'workspace')
db.WORK_DIR = str((root / workspace).resolve())
db.ATTACH_DIR = os.path.join(db.WORK_DIR, '_attachments')
os.makedirs(db.ATTACH_DIR, exist_ok=True)
read_cfg = db._load_cfg
write_lock = threading.RLock()


def load_cfg():
    cfg = read_cfg()
    cfg.setdefault('theme', native.get('theme', 'auto'))
    model = native.get('model', '')
    if model and native.get('provider') == 'openai':
        url = native.get('base_url', '').rstrip('/').removesuffix('/chat/completions')
        cfg.setdefault('api_providers', [dict(id='rust', name='Rust', base_url=url,
            api_key=native.get('api_key', ''), models=[model], enabled=True, protocol='openai')])
        if any(p.get('id') == 'rust' for p in cfg['api_providers']):
            cfg.setdefault('selected_model', model + '#api:rust')
    elif model:
        cfg.setdefault('selected_model', model)
    return cfg


def save_cfg(patch):
    with write_lock:
        cfg = read_cfg()
        cfg.update(patch or {})
        tmp = Path(db.CONFIG_PATH + '.tmp')
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), 'utf8')
        os.replace(tmp, db.CONFIG_PATH)
        return True


db._load_cfg = load_cfg
db._save_cfg = save_cfg
api = db.Api()
methods = {k: getattr(api, k) for k in vars(db.Api) if not k.startswith('_') and callable(getattr(api,k))}
try:
    channel = db._bot_channel()
    with db._BOT_LOCK:
        db._BOT_SESSIONS.update({str(k): v for k,v in (channel._data.get('sessions') or {}).items()
                                 if isinstance(v,str) and v})
except Exception:
    pass
output_lock = threading.Lock()


def handle(req):
    try:
        result = methods[req['method']](*req['args'])
        data = json.dumps(dict(id=req['id'], result=result), ensure_ascii=False, allow_nan=False)
    except Exception as exc:
        data = json.dumps(dict(id=req['id'], result=dict(ok=False,error=str(exc))))
    with output_lock:
        output.write(data.encode('utf8','replace') + b'\n')
        output.flush()


pool = ThreadPoolExecutor(12)
control = ThreadPoolExecutor(2)
for line in sys.stdin.buffer:
    request = json.loads(line)
    (control if request['method'] in ('cancel','confirm','voice_cancel','swarm_control') else pool).submit(handle, request)
try:
    api.remote_stop()
    api.voice_cancel()
finally:
    os._exit(0)
