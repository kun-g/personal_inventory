"""Shared candidate quantity/provenance normalization for drafts and recognition."""
import uuid
from inventory.quantities import grounded_quantity, quantity_value, has_quantity_information, quantity_locked

NOTE_LIMIT = 1000
TEXT_LIMITS = {'name':150, 'model':150, 'category':80, 'notes':1000}
NOTE_START = '用户提供的说明原文（仅供参考）：\n'
NOTE_END = '（说明原文结束）'


def without_source_notes(notes):
    """Remove copied source blocks, including embedded end markers and repeated blocks."""
    before, marker, after = notes.partition(NOTE_START)
    if not marker:return notes
    _, end, tail = after.rpartition(NOTE_END)
    return before.rstrip() + (tail if end else '')


def note_sources(batch, photos):
    # Prefer the candidate's photo-specific information over batch-wide references.
    return [(f'photo:{p}',batch.get('photo_notes',{}).get(p,'')) for p in photos]+[('note',batch.get('note',''))]


def quantity_from_notes(row, batch, photos, used_quotes=()):
    """Accept model extraction only with a valid value and a quote in this group's notes."""
    quantity, precision = row.get('quantity'), row.get('precision')
    unit, quote = row.get('unit'), row.get('quantity_quote')
    if (type(quantity) not in (int, float) or precision not in ('exact', 'estimate')
            or not isinstance(unit, str) or not unit.strip() or len(unit) > 20
            or not isinstance(quote, str) or not quote.strip() or len(quote) > NOTE_LIMIT):
        return {}
    try:quantity_value(quantity)
    except ValueError:return {}
    evidence=grounded_quantity(quote,unit.strip(),quantity,precision,note_sources(batch,photos),used_quotes)
    if evidence is None:
        return {}
    return dict(quantity=quantity, precision=precision, unit=unit.strip(), quantity_quote=quote,quantity_evidence=evidence)


def default_unit(row):
    if row.get('unit') in ('袋','盒'):return row['unit']
    name=row.get('name') if isinstance(row.get('name'),str) else ''
    if '袋' in name:return '袋'
    if any(word in name for word in ('盒','混装','一堆')):return '盒'
    return '件'


def normalize_quantity(row, batch, photos, originals, used_quotes):
    contributors=[s for s in originals if set(s.get('photos',[])) & set(photos)]
    locked=(len(contributors)>1 or any(quantity_locked(s,batch) for s in contributors)
            or quantity_locked({'photos':photos},batch))
    # Locks are authoritative and checked before a row can claim any source position.
    quantity={} if locked else quantity_from_notes(row,batch,photos,used_quotes)
    if quantity:
        used_quotes.update(quantity['quantity_evidence'])
    else:
        unknown=locked or any(has_quantity_information(text) for _,text in note_sources(batch,photos))
        quantity=dict(quantity=None if unknown else 1,precision='unknown' if unknown else 'exact',unit='件' if unknown else default_unit(row))
    lineage=list(dict.fromkeys(i for source in contributors for i in source.get('source_candidate_ids',[source.get('id')]) if i))
    return {**quantity,'quantity_locked':locked,**({'source_candidate_ids':lineage} if lineage else {})}


def candidate_notes(model_notes, batch, photos, quantity_quote=''):
    """Preserve source text ourselves, even if the model omits or rewrites it."""
    model_notes=without_source_notes(model_notes).replace('数量来自说明','模型提及的数量来源').replace('数量来自讲解','模型提及的数量来源')
    parts=[]
    if quantity_quote:parts.append('数量来自说明：'+quantity_quote)
    if batch.get('note','').strip():parts.append('整批说明：\n'+batch['note'])
    for photo in dict.fromkeys(photos):
        note=batch.get('photo_notes',{}).get(photo)
        if note and note.strip():parts.append(f'批次第 {batch["photos"].index(photo)+1} 张照片说明：\n'+note)
    if not parts:return model_notes
    # Preserve all source text and the quantity quote within item notes' 5,000 limit.
    # A closing label keeps trailing source whitespace intact when item validation strips the field.
    source_block=NOTE_START+'\n'.join(parts)+'\n'+NOTE_END
    limit=min(TEXT_LIMITS['notes'],5000-len(source_block)-2)
    return without_source_notes(model_notes)[:limit]+'\n\n'+source_block

def candidate(photo, location, **values):
    return dict(id=str(uuid.uuid4()),name=values.get('name') or '待确认物品',model=values.get('model',''),category=values.get('category',''),notes=values.get('notes',''),photos=[photo],location_id=location,quantity=None,precision='unknown',unit='件',condition='untested',identity='pending',selected=False,saved=False)

def recognized_candidate(row, batch, photos, location, *, share_note=False):
    entry=candidate(photos[0],location,**row)
    entry['photos']=list(dict.fromkeys(photos))
    from inventory.items.service import bound_assessments
    entry['photo_assessments']=bound_assessments(row.get('photo_assessments'), entry['photos'])
    entry.update({k:row[k] for k in ('quantity','precision','unit','quantity_locked','quantity_evidence','source_candidate_ids') if k in row})
    entry['notes']=candidate_notes(entry['notes'],batch,entry['photos'],row.get('quantity_quote',''))
    raw=row.get('attributes') if isinstance(row.get('attributes'), dict) else None
    if isinstance(raw, dict):
        # Ground only this candidate's photos. The batch note is shared, so it
        # counts only when the caller has already decided this is the sole item.
        from inventory.items.service import accept_extraction
        document=accept_extraction(entry.get('category') or '', raw,
            note=batch.get('note', '') if share_note else '',
            photo_notes=batch.get('photo_notes'), photos=entry['photos'])
        if document['capabilities'] or document['parameters']:
            entry['attributes']=document
    return entry
