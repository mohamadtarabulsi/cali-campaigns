import secrets
import threading
from datetime import datetime, timezone

from app import STATE
from preflight import public, run, save_private

LOCK=threading.Lock()
CURRENT=None


def status():
    with LOCK:
        if CURRENT:
            return dict(CURRENT)
    return {'state':'idle'}


def start(keys):
    global CURRENT
    with LOCK:
        if CURRENT and CURRENT['state']=='running':
            return dict(CURRENT)
        CURRENT={'id':'check_'+secrets.token_hex(8),'state':'running','stage':'Starting live audience check','processed':0,'started_at':datetime.now(timezone.utc).isoformat()}
        response=dict(CURRENT)
    def progress(values):
        with LOCK:
            CURRENT.update(values)
    def task():
        try:
            result=run(keys,progress=progress)
            with LOCK:
                CURRENT.update(state='complete',stage='Audience check complete',snapshot=public(result))
        except Exception as exc:
            with LOCK:
                CURRENT.update(state='failed',stage='Audience check stopped',error='Bird audience check failed. No messages were sent. '+type(exc).__name__)
        with LOCK:
            save_private(STATE/'preflight-job.json',CURRENT)
    threading.Thread(target=task,daemon=True).start()
    return response
