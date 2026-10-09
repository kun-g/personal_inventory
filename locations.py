"""HTTP adapters for versioned locations; mutations belong to the inventory kernel."""
from flask import jsonify
from inventory.context import Context
from inventory.locations.service import (UNLOCATED, CARRY, SYSTEM_TYPES, is_system_location,
    initialize, CreateLocation, RenameLocation, UpdateLocation, DeleteLocation, ArchiveLocation, RevertLocation)
from inventory.operations import apply
from operation_http import context, response


def install(app, body, identifier, text, now):
    with app.app_context():
        initialize(Context(app.db(), actor='worker'), app.logger)

    def legacy_rename(loc_id, name):
        return response(apply(context(), RenameLocation({'name': name}, target=loc_id)))

    app.rename_location = legacy_rename

    @app.put('/api/agent/locations/<loc_id>')
    @app.put('/api/locations/<loc_id>')
    def update_location(loc_id):
        return response(apply(context(), UpdateLocation(body(), target=loc_id)))

    @app.delete('/api/agent/locations/<loc_id>')
    @app.delete('/api/locations/<loc_id>')
    def delete_location(loc_id):
        return response(apply(context(), DeleteLocation(body(), target=loc_id)))

    @app.post('/api/agent/locations/<loc_id>/archive')
    @app.post('/api/locations/<loc_id>/archive')
    def archive_location(loc_id):
        return response(apply(context(), ArchiveLocation(body(), target=loc_id)))

    @app.post('/api/agent/locations/<loc_id>/revert')
    @app.post('/api/locations/<loc_id>/revert')
    def revert_location(loc_id):
        return response(apply(context(), RevertLocation(body(), target=loc_id)))

    @app.get('/api/locations/<loc_id>/history')
    def location_history(loc_id):
        return jsonify([dict(row) for row in app.db().execute(
            'SELECT * FROM location_history WHERE location_id=? ORDER BY id DESC', (identifier(loc_id),))])
