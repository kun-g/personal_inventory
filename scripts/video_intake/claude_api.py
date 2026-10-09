"""Minimal Anthropic Messages API client shared by the segment and classify steps.

Reads ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN, and optional ANTHROPIC_BASE_URL. Video frames
and narration are the user's private material; they are sent only to this configured endpoint.
"""
import base64
import json
import os
import re
import time

import httpx

MODEL = os.environ.get('VIDEO_INTAKE_MODEL', 'claude-opus-5-5')


def call(content, system='', max_tokens=4000, model=MODEL):
    key = os.environ.get('ANTHROPIC_API_KEY') or os.environ.get('ANTHROPIC_AUTH_TOKEN')
    if not key:
        raise SystemExit('需要 ANTHROPIC_API_KEY 或 ANTHROPIC_AUTH_TOKEN')
    base = os.environ.get('ANTHROPIC_BASE_URL', 'https://api.anthropic.com').rstrip('/')
    headers = {'anthropic-version': '2023-06-01', 'content-type': 'application/json',
               'x-api-key': key, 'authorization': f'Bearer {key}'}
    body = {'model': model, 'max_tokens': max_tokens, 'system': system,
            'messages': [{'role': 'user', 'content': content}]}
    for attempt in range(4):
        try:
            r = httpx.post(base + '/v1/messages', headers=headers, json=body, timeout=300, trust_env=False)
            if r.status_code in (429, 500, 502, 503, 529):
                raise httpx.HTTPStatusError('retryable', request=r.request, response=r)
            r.raise_for_status()
            return ''.join(b.get('text', '') for b in r.json()['content'] if b['type'] == 'text')
        except httpx.HTTPError:
            if attempt == 3:
                raise
            time.sleep(5 * (attempt + 1))


def image(path):
    return {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg',
                                        'data': base64.b64encode(open(path, 'rb').read()).decode()}}


def parse_json(text):
    """Accept a bare JSON object or one wrapped in a ```json fence."""
    m = re.search(r'```(?:json)?\s*(.*?)```', text, re.S)
    text = m.group(1) if m else text
    start = min(i for i in (text.find('{'), text.find('[')) if i >= 0)
    return json.loads(text[start:])
