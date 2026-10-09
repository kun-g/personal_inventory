"""Additive item showcase API: immutable provenance, explicit selection and receipts."""
import json

from flask import abort, jsonify

from app import identifier, text
from inventory.operations import apply
from inventory.showcase import service
from operation_http import context, response
from showcase_processing import PHOTO_ID, background_for, variant_name


def install(app, body, now):
    folder = app.config['DATA_DIR'] / 'photos'
    with app.app_context():
        service.initialize(app.db())

    def item(item_id):
        row = app.db().execute('SELECT * FROM items WHERE id=?', (identifier(item_id),)).fetchone()
        if row is None:
            abort(404, '物品不存在')
        return {**dict(row), 'photos': json.loads(row['photos'])}

    def photo_state(photo_id):
        if (folder / photo_id).is_file():
            return 'ready'
        row = app.db().execute('SELECT status FROM photo_jobs WHERE id=?', (photo_id,)).fetchone()
        return row['status'] if row else 'missing'

    def candidate_view(row):
        candidate = dict(row)
        candidate.update(label='AI 生成' if row['kind'] == 'generated' else '参考图',
                         status=photo_state(row['photo_id']), url='/photos/' + row['photo_id'])
        return candidate

    def current(record):
        selected = dict(app.db().execute('SELECT * FROM item_showcases WHERE item_id=?', (record['id'],)).fetchone())
        selected['confirmed_by_user'] = bool(selected['confirmed_by_user'])
        selected['background'] = background_for(record['category'])
        photo_id = selected['photo_id'] or next(iter(record['photos']), None)
        url = '/photos/' + photo_id if photo_id in record['photos'] else None
        resolved_kind, label = 'original', '实拍'
        source_url = None
        if selected['kind'] in ('reference', 'generated'):
            row = app.db().execute('SELECT * FROM showcase_candidates WHERE id=? AND item_id=?',
                                   (selected['candidate_id'], record['id'])).fetchone()
            if row:
                label = 'AI 生成' if row['kind'] == 'generated' else '参考图'
                source_url = row['source_url']
                if photo_state(row['photo_id']) == 'ready':
                    url, resolved_kind = '/photos/' + row['photo_id'], row['kind']
        elif selected['kind'] == 'cutout' and url and app.showcase_available(photo_id):
            url, resolved_kind = '/photos/' + variant_name(photo_id, 'cutout'), 'cutout'
            label = '实拍抠图'
        if resolved_kind == 'original':
            # Removed source, pending candidate or failed extraction: show an actual photo.
            photo_id = photo_id if photo_id in record['photos'] else next(iter(record['photos']), None)
            url, label = ('/photos/' + photo_id if photo_id else None), '实拍'
        selected.update(url=url, resolved_kind=resolved_kind, label=label, source_url=source_url,
                        fallback=resolved_kind != selected['kind'])
        selected['showcase_url'] = '/photos/' + variant_name(photo_id, 'showcase') if resolved_kind == 'cutout' else url
        if resolved_kind == 'cutout':
            attempt = app.db().execute('SELECT attempts FROM showcase_jobs WHERE photo_id=?', (photo_id,)).fetchone()[0]
            selected['url'] += f'?v={attempt}'
            selected['showcase_url'] += f'?v={attempt}'
        return selected

    def view(record):
        options = []
        for photo_id in record['photos']:
            row = app.db().execute('SELECT * FROM showcase_jobs WHERE photo_id=?', (photo_id,)).fetchone()
            job = dict(row) if row else {'photo_id': photo_id, 'status': 'queued', 'attempts': 0, 'error': None, 'result': '{}'}
            job['result'] = json.loads(job['result'])
            options.extend([
                {'kind': 'original', 'photo_id': photo_id, 'label': '实拍', 'status': photo_state(photo_id),
                 'url': '/photos/' + photo_id},
                {'kind': 'cutout', 'photo_id': photo_id, 'label': '实拍抠图', 'job': job,
                 'available': app.showcase_available(photo_id), 'preview_status': photo_state(photo_id),
                 'url': '/photos/' + variant_name(photo_id, 'cutout'),
                 'showcase_url': '/photos/' + variant_name(photo_id, 'showcase')},
            ])
        options.extend(candidate_view(row) for row in app.db().execute(
            'SELECT * FROM showcase_candidates WHERE item_id=? ORDER BY created_at,id', (record['id'],)))
        return {'item_id': record['id'], 'current': current(record), 'candidates': options,
                'history': [dict(row) for row in app.db().execute(
                    'SELECT * FROM showcase_history WHERE item_id=? ORDER BY id DESC', (record['id'],))]}

    @app.get('/api/items/showcases')
    def showcases():
        return jsonify([current({**dict(row), 'photos': json.loads(row['photos'])})
                        for row in app.db().execute('SELECT * FROM items')])

    @app.get('/api/items/<item_id>/showcase')
    def get_showcase(item_id):
        return jsonify(view(item(item_id)))

    app.current_showcase = current
    app.showcase_candidate_view = candidate_view
    app.showcase_background = background_for
    app.showcase_photo_state = photo_state

    @app.post('/api/agent/items/<item_id>/showcase/candidates')
    @app.post('/api/items/<item_id>/showcase/candidates')
    def add_candidate(item_id):
        return response(apply(context(), service.AddCandidate(body(), target=identifier(item_id))))

    @app.put('/api/agent/items/<item_id>/showcase')
    @app.put('/api/items/<item_id>/showcase')
    def select(item_id):
        return response(apply(context(), service.SelectShowcase(body(), target=identifier(item_id))))

    @app.post('/api/agent/items/<item_id>/showcase/retry')
    @app.post('/api/items/<item_id>/showcase/retry')
    def retry_showcase(item_id):
        return response(apply(context(), service.RetryShowcase(body(), target=identifier(item_id))))
