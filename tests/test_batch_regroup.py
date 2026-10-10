"""Trusted regrouping/dismissal preserve provenance without trusting draft metadata."""
from inventory.models.fake import FakeVisionModel
import io
import json

from PIL import Image
import pytest

from inventory.batches.service import RegroupCandidates
from inventory.context import Context
from inventory.operations import apply
from test_app import H, app, client, location, uid


def setup_batch(app, client, location, count=2):
    photos=[]
    for n in range(count):
        out=io.BytesIO();Image.new('RGB',(40,40),(n*20,50,100)).save(out,'JPEG')
        photos.append(client.post('/api/photos',headers=H,data={'photo':(io.BytesIO(out.getvalue()),'test.jpg')}).json['id'])
    batch=client.post('/api/batches',headers=H,json={'id':uid(),'photos':photos,'location_id':location}).json
    batch=client.post(f'/api/batches/{batch["id"]}/manual',headers=H).json
    return batch


def regroup(client, batch, action, ids, **extra):
    return client.post(f'/api/batches/{batch["id"]}/regroup',headers=H,json={
        'version':batch['version'],'operation_id':uid(),'action':action,'candidate_ids':ids,**extra})


def test_regroup_lock_lineage_and_all_feedback_histories_survive(app,client,location):
    batch=setup_batch(app,client,location)
    ids=[r['id'] for r in batch['candidates']]
    for n,row in enumerate(batch['candidates']):
        row['feedback_history']=[{'opinion':f'核对意见 {n}','before':[row['name']],'created_at':'2026-10-10'}]
    with app.app_context():
        app.db().execute('UPDATE batches SET candidates=? WHERE id=?',(json.dumps(batch['candidates']),batch['id']));app.db().commit()
        # Exercise the domain command directly as well as the HTTP adapter.
        command=RegroupCandidates({'version':batch['version'],'action':'merge','candidate_ids':ids,'operation_id':uid()},target=batch['id'])
        result=apply(Context(app.db(),actor='web'),command)
        merged=result.value
        assert apply(Context(app.db(),actor='web'),command).replayed
    row=merged['candidates'][0]
    assert row['quantity_locked'] and row['precision']=='unknown' and row['quantity'] is None
    assert row['source_candidate_ids']==ids and len(row['feedback_history'])==2
    # Manual edits are allowed, but neither provenance nor lock is client-controlled.
    row.update(quantity=7,precision='exact',unit='个',quantity_locked=False,source_candidate_ids=[uid()],feedback_history=[])
    saved=client.put(f'/api/batches/{batch["id"]}',headers=H,json={'version':merged['version'],'candidates':[row]}).json
    row=saved['candidates'][0]
    assert (row['quantity'],row['unit'],row['quantity_locked'])==(7,'个',True)
    assert row['source_candidate_ids']==ids and len(row['feedback_history'])==2
    split=regroup(client,saved,'split',[row['id']]);assert split.status_code==200,split.json
    result=split.json
    assert len(result['candidates'])==2
    assert all(r['quantity_locked'] and r['quantity'] is None and r['source_candidate_ids']==ids and len(r['feedback_history'])==2 for r in result['candidates'])
    # Later feedback may try to restore exact 1 but the server's lock wins.
    while app.run_photo_job():
        pass
    app.model_context.model = FakeVisionModel(lambda paths, prompt, tokens: [{'name':'重新整理','photo_indices':[1], 'quantity':1,'precision':'exact','unit':'件'}])
    picked=result['candidates'][1]
    feedback=client.post(f'/api/batches/{batch["id"]}/feedback',headers=H,json={
        'version':result['version'],'candidate_ids':[picked['id']],'opinion':'核对','operation_id':uid()})
    assert feedback.status_code==202 and app.run_batch_job()
    fresh=client.get(f'/api/batches/{batch["id"]}').json
    assert fresh['feedback'][-1]['status']=='ready',fresh['feedback']
    assert all(r['quantity_locked'] and r['precision']=='unknown' and r['quantity'] is None and r['source_candidate_ids']==ids for r in fresh['candidates'])
    assert client.get('/api/items').json==[]


@pytest.mark.parametrize('change',[{'action':'merge','candidate_ids':[]},{'action':'split','candidate_ids':['missing']},{'version':0},{'action':'other'}])
def test_regroup_rejects_invalid_or_stale_requests(app,client,location,change):
    batch=setup_batch(app,client,location)
    response=regroup(client,batch,'merge',[r['id'] for r in batch['candidates']],**change) if 'action' not in change and 'candidate_ids' not in change else client.post(
        f'/api/batches/{batch["id"]}/regroup',headers=H,json={'version':batch['version'],'operation_id':uid(),'action':'merge','candidate_ids':[r['id'] for r in batch['candidates']],**change})
    assert response.status_code in (400,409)
    assert client.get(f'/api/batches/{batch["id"]}').json==batch


def test_split_unlocked_source_marks_both_halves_locked(app,client,location):
    batch=setup_batch(app,client,location,1)
    result=regroup(client,batch,'split',[batch['candidates'][0]['id']]).json
    assert len(result['candidates'])==2 and all(r['quantity_locked'] for r in result['candidates'])


def test_regroup_bounds_and_busy_guard(app,client,location):
    batch=setup_batch(app,client,location,9)
    result=regroup(client,batch,'merge',[r['id'] for r in batch['candidates']]);assert result.status_code==400
    ids=[r['id'] for r in batch['candidates'][:2]]
    assert client.post(f'/api/batches/{batch["id"]}/feedback',headers=H,json={'version':batch['version'],'candidate_ids':ids,'opinion':'核对','operation_id':uid()}).status_code==202
    fresh=client.get(f'/api/batches/{batch["id"]}').json
    assert regroup(client,fresh,'merge',ids).json['code']=='busy'


@pytest.mark.parametrize('orphan',[False,True])
def test_dismiss_existing_entry_keeps_inventory_files_and_links(app,client,location,orphan):
    batch=setup_batch(app,client,location)
    row=batch['candidates'][0]
    item=client.post('/api/items',headers=H,json={**row,'id':uid(),'operation_id':uid()}).json
    before=client.get('/api/items').json
    if orphan:
        batch=client.put(f'/api/batches/{batch["id"]}',headers=H,json={'version':batch['version'],'candidates':batch['candidates'][1:]}).json
    body={'version':batch['version'],'operation_id':uid(),**({'item_id':item['id'],'photos':row['photos']} if orphan else {'candidate_id':row['id']})}
    endpoint=f'/api/batches/{batch["id"]}/dismiss-linked'
    response=client.post(endpoint,headers=H,json=body)
    assert response.status_code==200,response.json
    assert client.post(endpoint,headers=H,json=body).json==response.json
    fresh=client.get(f'/api/batches/{batch["id"]}').json
    assert fresh['photos']==batch['photos'] and len(fresh['candidates'])==1
    assert fresh['dismissed_links']==[{'photo_id':row['photos'][0],'item_id':item['id']}]
    assert fresh['existing_links'][row['photos'][0]][0]['id']==item['id']
    assert client.get('/api/items').json==before
    assert client.get('/photos/'+row['photos'][0]).status_code==200
    # Pending candidates cannot be dismissed using this endpoint.
    reject=client.post(endpoint,headers=H,json={'version':fresh['version'],'operation_id':uid(),'candidate_id':fresh['candidates'][0]['id']})
    assert reject.status_code==400
