"""Shared, timezone-explicit total-case limit for the two review queues."""
from datetime import datetime,timezone
import json
from pathlib import Path

BASE=Path(__file__).resolve().parents[1]/'review'
EXTRA=BASE.parents[1]/'four_hour_test/review/targeted_peak_20261209/queue.json'


def global_limit(settings,now=None):
    limit=int(settings.get('parallel_cases',14))
    schedule=settings.get('capacity_schedule')
    if schedule:
        switch=datetime.fromisoformat(schedule['switch_at'])
        if switch.tzinfo is None:raise ValueError('Capacity switch requires an explicit timezone')
        current=now if now is not None else datetime.now(timezone.utc)
        if current.tzinfo is None:raise ValueError('Current time requires an explicit timezone')
        if current>=switch:limit=int(schedule['parallel_cases_after'])
    if not 1<=limit<=14:raise ValueError('Require 1 to 14 simultaneous cases')
    return limit


def settings():
    return json.loads((BASE/'configs/execution.json').read_text(encoding='utf-8'))


def extra_running(process_info):
    if not EXTRA.exists():return 0
    task=json.loads(EXTRA.read_text(encoding='utf-8'))
    if task.get('status')!='running':return 0
    code,created=process_info(task.get('pid',0))
    return int(code==259 and (not task.get('process_created') or created==task['process_created']))
