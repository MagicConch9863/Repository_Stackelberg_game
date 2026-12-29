"""Start/reattach only this experiment; keep every console hidden."""
from pathlib import Path
import json
import sys
import time

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE/'code'))
from coordinator import STATUS,BOOTSTRAP,hidden_process,process_info,exclusive_lock


def watch():
    while not (STATUS/'STOP').exists():
        path=STATUS/'coordinator.json'
        state=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        if state.get('status') in ('completed','completed_with_failures'):return
        code,created=process_info(state.get('pid',0))
        alive=code==259 and created==state.get('process_created')
        if not alive:
            with (STATUS/'guard.log').open('a',encoding='utf-8') as stream:
                process=hidden_process([sys.executable,'-S','-u','-c',BOOTSTRAP,str(BASE/'code/coordinator.py')],stream)
                stream.write(f'{time.strftime("%Y-%m-%d %H:%M:%S")} Koordinator gestartet: PID {process.pid}\n')
        time.sleep(60)


if __name__=='__main__':
    STATUS.mkdir(parents=True,exist_ok=True)
    sys.stderr=(STATUS/'guard_stderr.log').open('a',encoding='utf-8',buffering=1)
    try:
        with exclusive_lock(STATUS/'guard.lock'):watch()
    except RuntimeError as exc:
        if 'Another coordinator holds' not in str(exc):raise
