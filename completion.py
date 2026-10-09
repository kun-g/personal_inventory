"""HTTP adapter for the per-item, read-only completion projection."""
import json

from flask import jsonify

from inventory.items.completion import completion
from inventory.values import identifier


def install(app):
    @app.get('/api/items/<item_id>/completion')
    def item_completion(item_id):
        item_id = identifier(item_id)
        conn = app.db()
        row = conn.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
        showcase = app.current_showcase({**dict(row), 'photos': json.loads(row['photos'])}) if row else None
        return jsonify(completion(conn, item_id, showcase=showcase))
