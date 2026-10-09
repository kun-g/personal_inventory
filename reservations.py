"""HTTP adapter for project stock; all writes use the inventory pipeline."""
from flask import jsonify

from inventory.context import Context
from inventory.values import identifier
from inventory.items.service import item_dict, MoveStock
from inventory.projects.service import (CreateProject, ProjectStock, availability,
                                        project_detail, project_dict, load_item, initialize)
from inventory.operations import apply
from operation_http import context, response


def install(app, body):
    with app.app_context():
        initialize(Context(app.db(), actor='worker'))

    @app.post('/api/projects')
    @app.post('/api/agent/projects')
    def create_project():
        return response(apply(context(), CreateProject(body())))

    @app.get('/api/projects')
    @app.get('/api/agent/projects')
    def list_projects():
        rows = app.db().execute('SELECT * FROM projects ORDER BY created_at, id').fetchall()
        return jsonify(projects=[project_dict(row) for row in rows])

    @app.get('/api/projects/<project_id>')
    @app.get('/api/agent/projects/<project_id>')
    def get_project(project_id):
        # Multiple projections are from the same SQLite read snapshot.
        with app.db():
            app.db().execute('BEGIN')
            return jsonify(project_detail(app.db(), identifier(project_id)))

    @app.post('/api/projects/<project_id>/stock')
    @app.post('/api/agent/projects/<project_id>/stock')
    def project_stock(project_id):
        return response(apply(context(), ProjectStock(body(), target=identifier(project_id))))

    @app.get('/api/items/<item_id>/availability')
    @app.get('/api/agent/items/<item_id>/availability')
    def item_availability(item_id):
        with app.db():
            app.db().execute('BEGIN')
            return jsonify(availability(app.db(), load_item(app.db(), identifier(item_id))))

    @app.get('/api/items/<item_id>')
    def item_detail(item_id):
        with app.db():
            app.db().execute('BEGIN')
            item = load_item(app.db(), identifier(item_id))
            return jsonify(**item_dict(item), availability=availability(app.db(), item))

    @app.post('/api/items/<item_id>/move')
    @app.post('/api/agent/items/<item_id>/move')
    def move_item(item_id):
        return response(apply(context(), MoveStock(body(), target=identifier(item_id))))
