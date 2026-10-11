"""Shared serialization, fenced JSON parsing and private output diagnostics."""
import json
import threading
from pathlib import Path
from inventory.models.errors import ModelError
from inventory.values import now

_MODEL_LOCK = threading.Lock()
_OUTPUT_LOCK = threading.Lock()


def record_model_output(ctx, paths, reason, raw):
    # May contain private label text; never write this to the application logger.
    if ctx.data_dir is None:
        return
    line = json.dumps({'at': now(), 'photos': [Path(p).name for p in paths],
                       'reason': reason, 'raw': raw}, ensure_ascii=False)
    with _OUTPUT_LOCK:
        with (ctx.data_dir / 'model-output.jsonl').open('a', encoding='utf-8') as stream:
            stream.write(line + '\n')


def parse_json_text(result):
    if result.startswith('```'):
        result = result.partition('\n')[2].rsplit('```', 1)[0].strip()
    return json.loads(result)


def complete_json(ctx, images, prompt, max_tokens=1800):
    with _MODEL_LOCK:
        result = ctx.model.complete(images, prompt, max_tokens=max_tokens)
    try:
        return parse_json_text(result)
    except json.JSONDecodeError:
        record_model_output(ctx, images, 'unparseable', result)
        raise ModelError('unparseable') from None
