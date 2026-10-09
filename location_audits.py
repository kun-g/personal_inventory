"""HTTP adapter for location audits. Writes go through inventory.operations.apply."""
from flask import jsonify

from inventory.audits.service import (PLACE_FIELDS, RECORD_FIELDS, REVERT_FIELDS,
                                      DecideIdleCandidate, PlaceFoundItem, RecordLocationAudit,
                                      RevertLocationAudit, due_locations, ensure_schema, findings, plan)
from inventory.errors import DomainError
from inventory.operations import apply
from inventory.values import identifier
from operation_http import context, response


def install(app, body, now):
    del now
    with app.app_context():
        ensure_schema(app.db())

    @app.get('/api/locations/<loc_id>/audit')
    def location_audit_plan(loc_id):
        return jsonify(plan(app.db(), identifier(loc_id)))

    @app.post('/api/locations/<loc_id>/audits')
    def record_location_audit(loc_id):
        payload = body()
        if set(payload) - RECORD_FIELDS:
            raise DomainError('audit_invalid', '请求里有无法识别的字段')
        return response(apply(context(), RecordLocationAudit(payload, target=identifier(loc_id))))

    @app.post('/api/locations/<loc_id>/audits/<audit_id>/revert')
    def revert_location_audit(loc_id, audit_id):
        payload = body()
        if set(payload) - REVERT_FIELDS:
            raise DomainError('audit_invalid', '请求里有无法识别的字段')
        command = RevertLocationAudit({**payload, 'audit_id': identifier(audit_id)},
                                      location_id=identifier(loc_id))
        return response(apply(context(), command))

    @app.get('/api/audits/due')
    def locations_due_for_audit():
        return jsonify(due_locations(app.db()))

    @app.get('/api/audits/findings')
    def missing_findings():
        return jsonify(findings(app.db()))

    @app.post('/api/audits/findings/<int:finding_id>/place')
    def place_found_item(finding_id):
        payload = body()
        if set(payload) - PLACE_FIELDS:
            raise DomainError('audit_invalid', '请求里有无法识别的字段')
        command = PlaceFoundItem({**payload, 'finding_id': finding_id})
        return response(apply(context(), command))

    @app.post('/api/audits/idle')
    def decide_idle_candidate():
        return response(apply(context(), DecideIdleCandidate(body())))
