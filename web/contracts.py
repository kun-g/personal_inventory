"""Explicit API registry, independent of Flask startup and inventory data.

Aliases are expanded from this reviewed registry, never discovered from Flask:
route coverage tests must fail when a new operation lacks a contract. Dedicated
MCP requests retain their historical command shapes and receipts on the same
canonical handlers. Deprecated aliases pin the MCP actor for old clients.
"""
from dataclasses import dataclass, replace

from pydantic import BaseModel

from inventory import schema as common
from inventory.audits import schema as audits
from inventory.batches import schema as batches
from inventory.digital import schema as digital
from inventory.items import schema as items
from inventory.jobs import schema as jobs
from inventory.live import schema as live
from inventory.locations import schema as locations
from inventory.photos import schema as photos
from inventory.purchases import schema as purchases
from inventory.recognition import schema as recognition
from inventory.showcase import schema as showcase
from web import schema as web


@dataclass(frozen=True)
class Operation:
    path: str
    method: str
    name: str
    result: type[BaseModel]
    request: type[BaseModel] = common.IgnoredBody
    errors: tuple[str, ...] = ()
    statuses: tuple[int, ...] = (200,)
    query: type[BaseModel] = common.EmptyRequest
    request_media: str = 'application/json'
    response_media: tuple[str, ...] = ('application/json',)
    authenticated: bool = True
    alias_of: str | None = None
    mcp_request: type[BaseModel] | None = None

    @property
    def error_codes(self):
        # Shared transport/exception boundary; domain errors are listed per operation.
        codes = {'internal', 'integrity_conflict'}
        if self.authenticated:
            codes.add('auth_required')
        if self.method != 'GET':
            codes.update(('forbidden', 'invalid', 'payload_too_large', 'unsupported_media_type'))
        return tuple(sorted(codes | set(self.errors)))


def codes(value):
    return tuple(value.split())


WRITE = codes('invalid not_found operation_reused')
EDIT = WRITE + codes('version_conflict')
ITEM = EDIT + codes('location_missing id_taken')
REVIEW = EDIT + codes('busy invalid_state location_missing id_taken already_linked')
LOCATION = WRITE + codes('location_version_conflict location_cycle location_parent_missing location_code_conflict system_location')
AUDIT = WRITE + codes('audit_invalid audit_not_auditable')

# One entry per method (HEAD/OPTIONS are Flask's automatic protocol support).
OPERATIONS = (
    Operation('/photos/<name>', 'GET', 'photo_file', photos.PhotoFile,
              errors=codes('not_found range_not_satisfiable'), statuses=(200, 206, 304),
              response_media=('image/jpeg', 'image/png', 'image/webp', 'image/heic', 'image/svg+xml')),
    Operation('/api/openapi.json', 'GET', 'openapi', web.OpenAPIResult),
    Operation('/api/operations/<operation_id>', 'GET', 'operation', common.OperationReceipt,
              errors=codes('invalid not_found')),
    Operation('/api/meta', 'GET', 'meta', web.MetaResult),
    Operation('/api/session', 'GET', 'session', web.SessionResult, authenticated=False),
    Operation('/api/login', 'POST', 'login', common.OkResult, web.LoginRequest,
              codes('auth_required rate_limited'), authenticated=False),
    Operation('/api/logout', 'POST', 'logout', common.OkResult),
    Operation('/api/categories', 'GET', 'categories', web.CategoriesResult),
    Operation('/api/locations', 'GET', 'locations', locations.LocationsResult),
    Operation('/api/locations', 'POST', 'create_location', locations.Location,
              locations.CreateLocation, codes('invalid operation_reused id_taken'), (200, 201)),
    Operation('/api/locations/<loc_id>', 'PATCH', 'rename_location', common.OkResult,
              locations.RenameLocation, WRITE),
    Operation('/api/locations/<loc_id>', 'PUT', 'update_location', locations.LocationChanged,
              locations.UpdateLocation, LOCATION),
    Operation('/api/locations/<loc_id>', 'DELETE', 'delete_location', locations.LocationDeleted,
              locations.LocationVersionRequest, LOCATION + codes('location_not_empty')),
    Operation('/api/locations/<loc_id>/archive', 'POST', 'archive_location', locations.LocationChanged,
              locations.ArchiveLocation, LOCATION),
    Operation('/api/locations/<loc_id>/revert', 'POST', 'revert_location', locations.LocationChanged,
              locations.RevertLocation, LOCATION + codes('location_deleted')),
    Operation('/api/locations/<loc_id>/history', 'GET', 'location_history', locations.LocationHistory,
              errors=codes('invalid')),
    Operation('/api/locations/<loc_id>/qr', 'GET', 'location_qr', web.QRResult,
              errors=codes('invalid not_found range_not_satisfiable'), statuses=(200, 206), response_media=('image/png',)),
    Operation('/api/items', 'GET', 'items', items.ItemsResult, errors=codes('invalid'), query=items.ItemQuery),
    Operation('/api/items', 'POST', 'create_item', items.Item, items.CreateItem, ITEM, (201,),
              mcp_request=items.AgentCreateItem),
    Operation('/api/items/<item_id>', 'GET', 'item', items.Item, errors=codes('invalid not_found')),
    Operation('/api/items/<item_id>', 'PUT', 'update_item', items.Item, items.UpdateItem, ITEM),
    Operation('/api/items/<item_id>/history', 'GET', 'item_history', common.HistoryResult),
    Operation('/api/items/<item_id>/revert', 'POST', 'revert_item', items.Item,
              common.RevertRequest, ITEM + codes('stock_committed')),
    Operation('/api/items/<item_id>/move', 'POST', 'move_stock', items.StockMoved, items.MoveStock,
              EDIT + codes('not_on_hand quantity_unconfirmed invalid_quantity insufficient_available location_missing location_archived same_location item_exists quantity_precision')),
    Operation('/api/jobs/<kind>/<job_id>', 'GET', 'job', jobs.JobResult, errors=codes('not_found')),
    Operation('/api/photos', 'POST', 'upload_photo', photos.UploadedPhoto, photos.UploadPhoto,
              request_media='multipart/form-data'),
    Operation('/api/live/hints', 'POST', 'live_hint', live.LiveHint, live.LiveHintRequest,
              codes('rate_limited'), request_media='multipart/form-data'),
    Operation('/api/live/recordings', 'POST', 'start_live_recording', live.LiveRecording,
              live.StartLiveRecording, codes('invalid_state'), (200, 201)),
    Operation('/api/live/recordings/<recording_id>', 'GET', 'live_recording', live.LiveRecording,
              errors=codes('invalid not_found')),
    Operation('/api/live/recordings/<recording_id>/segments', 'POST', 'upload_live_segment', live.LiveRecording,
              live.LiveSegmentUpload, codes('not_found invalid_state'), request_media='multipart/form-data'),
    Operation('/api/live/recordings/<recording_id>/end', 'POST', 'end_live_recording', live.LiveRecording,
              live.FinishLiveRecording, codes('not_found invalid_state')),
    Operation('/api/live/recordings/<recording_id>/batch', 'POST', 'link_live_recording', live.LiveRecording,
              live.LinkLiveRecording, codes('not_found invalid_state')),
    Operation('/api/live/recordings/<recording_id>/backfill', 'POST', 'retry_live_backfill', live.LiveRecording,
              errors=codes('not_found invalid_state'), statuses=(200, 202)),
    Operation('/api/client-events', 'POST', 'client_events', web.ClientEventsResult,
              web.ClientEventsRequest, codes('invalid rate_limited')),
    Operation('/api/showcase/photos/<kind>', 'POST', 'upload_showcase_photo', photos.UploadedPhoto,
              photos.UploadPhoto, request_media='multipart/form-data'),
    Operation('/api/photos/status', 'GET', 'photo_statuses', photos.PhotoStatuses),
    Operation('/api/photos/<photo_id>/retry', 'POST', 'retry_photo', photos.RetryPhotoResult),
    Operation('/api/items/<item_id>/recognition', 'POST', 'request_recognition', recognition.RecognitionResult,
              errors=WRITE, statuses=(200, 202), mcp_request=recognition.RequestRecognition),
    Operation('/api/items/<item_id>/recognition', 'GET', 'recognition', recognition.RecognitionStatus),
    Operation('/api/batches', 'GET', 'batches', batches.BatchesResult),
    Operation('/api/batches/<bid>', 'GET', 'batch', batches.Batch, errors=codes('not_found')),
    Operation('/api/batches', 'POST', 'collect_batch', batches.Batch, batches.CollectBatch,
              WRITE + codes('batch_notes_conflict'), (200, 201), mcp_request=batches.AgentCollectBatch),
    Operation('/api/batches/<bid>', 'PUT', 'save_draft', batches.Batch, batches.SaveDraft, REVIEW),
    Operation('/api/batches/<bid>/retry', 'POST', 'retry_batch', batches.Batch,
              errors=codes('not_found invalid_state'), statuses=(202,)),
    Operation('/api/batches/<bid>/manual', 'POST', 'manual_batch', batches.Batch, errors=codes('not_found')),
    Operation('/api/batches/<bid>/commit', 'POST', 'commit_batch', batches.Batch, batches.CommitBatch, REVIEW,
              mcp_request=batches.CommitCandidates),
    Operation('/api/batches/<bid>/feedback', 'POST', 'batch_feedback', batches.Batch,
              batches.GiveFeedback, REVIEW, (200, 202)),
    Operation('/api/batches/<bid>/regroup', 'POST', 'regroup_candidates', batches.Batch,
              batches.RegroupCandidates, REVIEW),
    Operation('/api/batches/<bid>/dismiss-linked', 'POST', 'dismiss_linked', batches.Batch,
              batches.DismissLinked, REVIEW),
    Operation('/api/batches/<bid>/candidates/<cid>/duplicates', 'GET', 'candidate_duplicates', batches.DuplicatesResult,
              errors=codes('not_found'), query=batches.DuplicateQuery),
    Operation('/api/batches/<bid>/merge', 'POST', 'merge_candidate', batches.CandidateMerged,
              batches.MergeCandidate, REVIEW + codes('quantity_unconfirmed unit_mismatch quantity_precision same_location invalid_quantity not_on_hand')),
    Operation('/api/candidate-merges/<merge_id>', 'GET', 'candidate_merge', batches.CandidateMergeRecord,
              errors=codes('not_found')),
    Operation('/api/candidate-merges/<merge_id>/revert', 'POST', 'revert_candidate_merge', batches.CandidateMergeReverted,
              common.VersionRequest, REVIEW + codes('stock_committed')),
    Operation('/api/attribute-schemas', 'GET', 'attribute_schemas', items.AttributeSchemas),
    Operation('/api/items/<item_id>/attributes', 'GET', 'attributes', items.AttributeView,
              errors=codes('invalid not_found'), query=items.AttributeQuery),
    Operation('/api/attributes/search', 'GET', 'search_attributes', items.AttributeMatches,
              errors=codes('invalid'), query=items.AttributeSearchQuery),
    Operation('/api/items/<item_id>/attributes', 'PUT', 'set_attributes', items.AttributesChanged,
              items.SetAttributes, EDIT),
    Operation('/api/items/<item_id>/attributes/revert', 'POST', 'revert_attributes', items.AttributesReverted,
              common.RevertRequest, EDIT + codes('stock_committed')),
    Operation('/api/items/<item_id>/book-lookup', 'POST', 'lookup_book', items.BookLookupResult,
              items.BookLookup, EDIT + codes('invalid_isbn')),
    Operation('/api/items/<item_id>/book-lookup/<lookup_id>', 'GET', 'book_lookup', items.BookLookupResult,
              errors=codes('invalid not_found')),
    Operation('/api/items/<item_id>/book-lookup/apply', 'POST', 'apply_book_candidate', items.AttributesChanged,
              items.ApplyBookCandidate, EDIT + codes('invalid_isbn')),
    Operation('/api/items/<item_id>/completion', 'GET', 'completion', items.CompletionResult,
              errors=codes('invalid not_found')),
    Operation('/api/items/<item_id>/purchases', 'GET', 'item_purchases', purchases.PurchaseView,
              errors=codes('invalid not_found')),
    Operation('/api/items/<item_id>/purchases', 'POST', 'record_purchase', purchases.PurchaseView,
              purchases.RecordPurchase, EDIT + codes('id_taken'), (201,)),
    Operation('/api/items/<item_id>/purchases/<purchase_id>', 'PUT', 'update_purchase', purchases.PurchaseView,
              purchases.UpdatePurchase, EDIT),
    Operation('/api/items/<item_id>/purchases/<purchase_id>/revert', 'POST', 'revert_purchase', purchases.PurchaseView,
              purchases.RevertPurchase, EDIT),
    Operation('/api/items/<item_id>/purchase-links', 'POST', 'decide_purchase_link', purchases.PurchaseView,
              purchases.DecideLink, EDIT + codes('already_linked')),
    Operation('/api/purchase-lines/<line_id>/items', 'GET', 'purchase_line_items', purchases.LinePurchases,
              errors=codes('not_found')),
    Operation('/api/digital/holdings', 'GET', 'digital_holdings', digital.HoldingsResult,
              errors=codes('invalid'), query=digital.HoldingQuery),
    Operation('/api/digital/holdings', 'POST', 'create_digital_holding', digital.HoldingView,
              digital.CreateHolding, WRITE + codes('id_taken'), (201,)),
    Operation('/api/digital/holdings/<holding_id>', 'GET', 'digital_holding', digital.HoldingDetail,
              errors=codes('invalid not_found'), query=digital.DetailQuery),
    Operation('/api/digital/holdings/<holding_id>', 'PUT', 'update_digital_holding', digital.HoldingView,
              digital.UpdateHolding, EDIT + codes('id_taken')),
    Operation('/api/digital/holdings/<holding_id>/status', 'POST', 'change_digital_status', digital.HoldingView,
              digital.ChangeStatus, EDIT),
    Operation('/api/digital/holdings/<holding_id>/charges', 'POST', 'record_digital_charge', digital.ChargeRecorded,
              digital.RecordCharge, WRITE + codes('id_taken'), (201,)),
    Operation('/api/digital/summary', 'GET', 'digital_summary', digital.Summary,
              errors=codes('invalid'), query=digital.AsOfQuery),
    Operation('/api/digital/upcoming', 'GET', 'digital_upcoming', digital.Upcoming,
              errors=codes('invalid'), query=digital.WindowQuery),
    Operation('/api/digital/risks', 'GET', 'digital_risks', digital.Risks,
              errors=codes('invalid'), query=digital.RiskQuery),
    Operation('/api/digital/similar', 'GET', 'digital_similar', digital.Similar,
              errors=codes('invalid'), query=digital.SimilarQuery),
    Operation('/api/consumables', 'GET', 'consumables', items.ConsumablesResult,
              errors=codes('invalid'), query=items.ConsumableQuery),
    Operation('/api/consumables/<item_id>/actions', 'POST', 'consumable_action', items.ConsumableActionResult,
              items.ConsumableAction, EDIT),
    Operation('/api/items/showcases', 'GET', 'showcases', showcase.ShowcasesResult),
    Operation('/api/items/<item_id>/showcase', 'GET', 'showcase', showcase.ShowcaseView,
              errors=codes('invalid not_found')),
    Operation('/api/items/<item_id>/showcase/candidates', 'POST', 'add_showcase_candidate', showcase.ShowcaseCandidate,
              showcase.AddCandidate, WRITE, (201,)),
    Operation('/api/items/<item_id>/showcase', 'PUT', 'select_showcase', showcase.Showcase,
              showcase.SelectShowcase, EDIT + codes('not_ready')),
    Operation('/api/items/<item_id>/showcase/retry', 'POST', 'retry_showcase', showcase.ShowcaseJob,
              showcase.RetryShowcase, WRITE, (202,)),
    Operation('/api/locations/<loc_id>/audit', 'GET', 'audit_plan', audits.AuditPlan,
              errors=codes('invalid not_found')),
    Operation('/api/locations/<loc_id>/audits', 'POST', 'record_audit', audits.AuditRecorded,
              audits.RecordLocationAudit, AUDIT + codes('audit_stale audit_observation_used location_missing id_taken version_conflict'), (200, 201)),
    Operation('/api/locations/<loc_id>/audits/<audit_id>/revert', 'POST', 'revert_audit', audits.AuditReverted,
              audits.AuditRequest, AUDIT + codes('audit_not_latest audit_revert_conflict location_missing version_conflict')),
    Operation('/api/audits/due', 'GET', 'audits_due', audits.DueLocations),
    Operation('/api/audits/findings', 'GET', 'audit_findings', audits.FindingsResult),
    Operation('/api/audits/findings/<int:finding_id>/place', 'POST', 'place_found_item', audits.FoundItemPlaced,
              audits.PlaceFoundItem, AUDIT + codes('audit_finding_closed audit_place_conflict location_missing version_conflict'), (200, 201)),
    Operation('/api/audits/idle', 'POST', 'decide_idle', audits.IdleDecision,
              audits.DecideIdleCandidate, AUDIT + codes('idle_already_settled idle_not_candidate location_missing version_conflict'), (200, 201)),
)


def registry():
    """Return canonical operations and the one-version deprecated MCP aliases."""
    aliases = [replace(op, path='/api/agent/' + op.path.removeprefix('/api/'),
                       name='agent_' + ('commit_candidates' if op.name == 'commit_batch' else op.name),
                       alias_of=op.path, request=op.mcp_request or op.request, mcp_request=None)
               for op in OPERATIONS
               if (op.method != 'GET' and op.name not in ('login', 'logout')) or op.name == 'operation']
    return (*OPERATIONS, *aliases)
