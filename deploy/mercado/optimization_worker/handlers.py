"""Resolve verified inputs and validate provider outputs before submission."""
import base64
import hashlib
import re

from .domain import contracts, canonical_hash, validate_garment_usage, DomainError, validate_input, validate_result, product_facts_from_snapshot

TASK_TYPES = ('product.facts', 'research.keywords', 'research.bestseller', 'gallery.collect',
              'title.generate', 'image.generate', 'image.qc')


class CapabilityMissing(Exception):
    pass


VISUAL_CATEGORY_FIELDS = frozenset({'服装类别', '类别', 'category'})


def keyword_visual_facts(artifact):
    from .facts_merge import BLOCKED_VALUE, VISUAL_FIELDS

    result = artifact.get('payload') if isinstance(artifact, dict) else None
    if not isinstance(result, dict):
        return []
    evidence, facts = result.get('evidence'), result.get('facts')
    if not isinstance(evidence, list) or not isinstance(facts, list):
        return []
    image_ids = set()
    for entry in evidence:
        if not isinstance(entry, dict):
            continue
        ref, source = entry.get('id'), entry.get('source')
        match = re.fullmatch(r'image:([1-9][0-9]*)', ref) if isinstance(ref, str) else None
        if match and isinstance(source, str) and re.fullmatch(
                r'artifact:' + match[1] + r':sha256:[0-9a-f]{64}', source):
            image_ids.add(ref)
    visual = []
    for fact in facts:
        if not isinstance(fact, dict) or fact.get('category') != 'visual':
            continue
        name, value, refs = (fact.get(k) for k in ('name', 'value', 'evidence_ids'))
        if (isinstance(name, str) and name.strip().casefold() in VISUAL_FIELDS
                and isinstance(value, str) and value.strip() and not BLOCKED_VALUE.search(value)
                and isinstance(refs, list) and refs
                and all(isinstance(ref, str) and ref in image_ids for ref in refs)):
            visual.append({'name': name.strip(), 'value': value.strip()})
    return visual


def _garment_context(client, claim, snapshot, artifact):
    """Validate frozen IDs before fetching any pixels. Never follow origin/alias IDs."""
    payload = claim['payload']
    plan_id = payload['generation_plan_id']
    plan = artifact['payload']
    qc = claim['task_type'] == 'image.qc'
    target = claim.get('generation_target_artifact_id') if qc else payload['target_artifact_id']
    sources, targets = plan.get('source_artifact_ids'), plan.get('target_artifact_ids')
    rows = plan.get('source_manifest')
    error = DomainError('invalid_image_input', '生成计划、候选图、构图或颜色依据不匹配，请重新核对。')

    def owned(item, ref):
        return (str(item.get('artifact_id')) == ref and item.get('case_id') == snapshot.get('case_id')
                and item.get('company_id') == claim['company_id'])

    if (not owned(artifact, plan_id) or artifact.get('mime_type') not in (None, False, 'application/json')
            or artifact.get('data') or artifact.get('digest') != canonical_hash(plan)
            or plan.get('selection_version') != 2 or plan.get('operation') != 'garment_swap'
            or snapshot.get('company_id') != claim['company_id'] or not snapshot.get('case_id')
            or plan.get('case_id') != snapshot['case_id'] or snapshot.get('snapshot_id') != claim['snapshot_id']
            or plan.get('snapshot_id') != claim['snapshot_id']
            or not isinstance(sources, list) or not sources or not isinstance(targets, list) or target not in targets
            or any(not isinstance(s, str) or not re.fullmatch('[1-9][0-9]*', s) for s in sources + targets)
            or len(set(sources + targets + [plan_id])) != len(sources) + len(targets) + 1
            or not isinstance(plan.get('target_digests'), dict) or set(plan['target_digests']) != set(targets)
            or not isinstance(rows, list) or len(rows) != len(sources)
            or not all(isinstance(row, dict) and row.get('artifact_id') == ref and row.get('order') == i
                       and isinstance(row.get('digest'), str) and re.fullmatch('[a-f0-9]{64}', row['digest'])
                       for i, (row, ref) in enumerate(zip(rows, sources)))
            or len({row['digest'] for row in rows}) != len(rows)
            or not isinstance(plan.get('target_color'), str) or not plan['target_color'].strip()
            or ('anchor_artifact_id' not in plan or plan['anchor_artifact_id'] not in [None, *sources])
            or (not qc and sources != payload['source_artifact_ids'])):
        raise error
    selection = dict(plan, generation_plan_id=plan_id, plan_digest=artifact['digest'])
    styling = claim.get('styling_context')
    contracts.validate_styling_context(selection, target, styling)
    if styling:
        selection['styling_context'] = styling
    # Snapshot images, URLs, titles and other variants are not visual evidence for this task.
    context = dict(snapshot=dict(snapshot, payload={}), artifacts={plan_id: artifact}, selection=selection)
    if styling and not qc and 'styling_prior_attempts' in claim:
        spent = claim['styling_prior_attempts']
        if type(spent) is not int or not 0 <= spent < 3:
            raise error
        context['styling_prior_attempts'] = spent
    digests = {row['artifact_id']: row['digest'] for row in rows}
    digests[target] = plan['target_digests'][target]
    refs = [target, *sources]
    if qc:
        usage = claim.get('generation_usage')
        validate_garment_usage(selection, usage, target)
        candidate = payload['image_artifact_id']
        if (type(claim.get('generation_task_id')) is not int or claim['generation_task_id'] <= 0
                or candidate in sources + targets + [plan_id]):
            raise error
        refs = [target, *usage['selected_reference_ids'], candidate]
        context.update(qc_target_artifact_id=target, generation_task_id=claim['generation_task_id'], usage=usage)
    if styling and styling['anchor_artifact_id']:
        anchor = styling['anchor_artifact_id']
        if anchor in refs:
            raise error
        digests[anchor] = styling['anchor_digest']
        refs.insert(len(refs) - int(qc), anchor)
    for ref in refs:
        image = client.artifact(ref)
        if (not owned(image, ref) or image.get('mime_type') not in ('image/jpeg', 'image/png', 'image/webp')
                or not image.get('data')):
            raise error
        try:
            digest = hashlib.sha256(base64.b64decode(image['data'], validate=True)).hexdigest()
        except (TypeError, ValueError) as exc:
            raise error from exc
        if digest != image.get('digest') or digest != digests.get(ref, digest):
            raise error
        context['artifacts'][ref] = image
    return context


def _patrol_facts_context(client, claim, snapshot):
    """Use only the server-selected clothing images, never the live listing as well."""
    images = claim['payload']['patrol_images']
    error = DomainError('invalid_input', 'Patrol facts image evidence changed')
    if (snapshot.get('snapshot_id') != claim['snapshot_id'] or snapshot.get('company_id') != claim['company_id']
            or not isinstance(images, list) or not 1 <= len(images) <= 100):
        raise error
    artifacts = {}
    for row in images:
        ref = row.get('artifact_id') if isinstance(row, dict) else None
        if (not isinstance(ref, str) or not re.fullmatch('[1-9][0-9]*', ref) or ref in artifacts
                or type(row.get('case_id')) is not int or row['case_id'] <= 0
                or not isinstance(row.get('digest'), str) or not re.fullmatch('[0-9a-f]{64}', row['digest'])):
            raise error
        image = client.artifact(ref)
        if (str(image.get('artifact_id')) != ref or image.get('case_id') != row['case_id']
                or image.get('company_id') != claim['company_id'] or image.get('digest') != row.get('digest')
                or image.get('mime_type') not in ('image/png', 'image/jpeg', 'image/webp') or not image.get('data')):
            raise error
        try:
            raw = base64.b64decode(image['data'], validate=True)
        except (TypeError, ValueError) as exc:
            raise error from exc
        if hashlib.sha256(raw).hexdigest() != row['digest']:
            raise error
        artifacts[ref] = image
    return {'snapshot': snapshot, 'artifacts': artifacts}


def prepare(client, claim):
    kind, payload = claim['task_type'], claim['payload']
    validate_input(kind, payload)
    if kind == 'research.keywords':
        ref = payload['facts_artifact_id']
        artifact = client.artifact(ref)
        if str(artifact.get('artifact_id')) != ref or artifact.get('company_id') != claim['company_id']:
            raise DomainError('invalid_input', 'Keyword facts artifact does not match task ownership')
        context = {'visual_facts': keyword_visual_facts(artifact), 'artifacts': {}}
        if payload.get('title_strategy') == 'mlm-suggestions-v1':
            snap = client.snapshot(claim['snapshot_id'])
            listing = snap.get('payload') or {}
            context['title_claim'] = {key:claim[key] for key in
                                     ('id','company_id','snapshot_id','input_hash','lease_epoch','task_type')}
            context['listing_context'] = {key:listing[key] for key in ('title','category_id') if key in listing}
        return context
    snapshot = client.snapshot(claim['snapshot_id'])
    if kind == 'product.facts' and payload['product_snapshot_id'] != str(claim['snapshot_id']):
        raise DomainError('invalid_input', 'Product snapshot does not match claim')
    if kind == 'product.facts' and 'patrol_images' in payload:
        return _patrol_facts_context(client, claim, snapshot)
    context = {'snapshot': snapshot, 'artifacts': {}}
    if kind in ('image.generate', 'image.qc'):
        ref = payload['generation_plan_id']
        artifact = client.artifact(ref)
        plan = artifact.get('payload')
        if isinstance(plan, dict) and ('selection_version' in plan or 'source_manifest' in plan):
            return _garment_context(client, claim, snapshot, artifact)
        if claim.get('styling_context') is not None:
            raise DomainError('invalid_image_input', '历史计划不允许搭配指令')
        context['artifacts'][ref] = artifact
    snapshot_payload = snapshot.get('payload')
    source_refs = []
    if kind != 'image.qc' and payload.get('title_strategy') != 'mlm-suggestions-v1' and isinstance(snapshot_payload, dict):
        source_refs = list(snapshot_payload.get('source_image_artifact_ids') or [])
        if kind == 'product.facts':
            source_refs.extend(row['artifact_id'] for row in (snapshot_payload.get('source_images') or []) if isinstance(row, dict) and row.get('artifact_id'))
    for reference in dict.fromkeys(str(value) for value in source_refs):
        artifact = client.artifact(str(reference))
        if artifact.get('case_id') != snapshot.get('case_id') or artifact.get('company_id') != claim.get('company_id') or not artifact.get('data'):
            raise DomainError('invalid_input', 'Source image ownership does not match task')
        context['artifacts'][str(reference)] = artifact
    for name, value in payload.items():
        if name == 'generation_plan_id' and value in context['artifacts']:
            continue
        if name.endswith('_artifact_id') or name == 'generation_plan_id':
            context['artifacts'][value] = client.artifact(value)
        elif name == 'source_artifact_ids':
            for reference in value:
                context['artifacts'][reference] = client.artifact(reference)
    if kind == 'image.generate':
        images = [*payload['source_artifact_ids'], payload['target_artifact_id']]
        for reference in images:
            image = context['artifacts'][reference]
            if image.get('mime_type') not in ('image/jpeg', 'image/png', 'image/webp') or not image.get('data'):
                raise DomainError('invalid_image_input', '服装参考图和目标构图图必须是已保存的图片。')
        plan = context['artifacts'][payload['generation_plan_id']]
        if (plan.get('mime_type') not in (None, False, 'application/json')
                or not isinstance(plan.get('payload'), dict) or plan.get('data')):
            raise DomainError('invalid_image_input', '生成计划必须是 JSON 格式的计划产物。')
    if kind == 'image.qc':
        plan = context['artifacts'][payload['generation_plan_id']].get('payload')
        if isinstance(plan, dict):
            references = []
            for field in ('source_artifact_ids', 'target_artifact_ids'):
                values = plan.get(field, [])
                if not isinstance(values, list) or len(values) > 100 or any(not isinstance(v, str) or not v for v in values):
                    raise DomainError('invalid_input', 'Invalid generation plan original references')
                if field == 'source_artifact_ids':
                    references.extend(values)
            target = claim.get('generation_target_artifact_id')
            generation = claim.get('generation_task_id')
            if target and type(generation) is int and target in plan.get('target_artifact_ids', []):
                references.append(target)
            for reference in references:
                if reference not in context['artifacts']:
                    context['artifacts'][reference] = client.artifact(reference)
            if target and type(generation) is int and target in plan.get('target_artifact_ids', []):
                image = context['artifacts'][payload['image_artifact_id']]
                original = context['artifacts'][target]
                plan_artifact = context['artifacts'][payload['generation_plan_id']]
                if all(a.get('case_id') == snapshot.get('case_id') and a.get('company_id') == claim.get('company_id') for a in [image, original, plan_artifact] + [context['artifacts'][r] for r in plan.get('source_artifact_ids', [])]) and str(plan.get('snapshot_id')) == str(claim['snapshot_id']):
                    context['qc_target_artifact_id'] = target
                    context['generation_task_id'] = generation
    return context


def product_facts(context):
    return product_facts_from_snapshot(context['snapshot'])


def validate_output(client, claim, output, request_id=None):
    kind, payload = claim['task_type'], claim['payload']
    validate_result(kind, output)
    if kind == 'gallery.collect':
        if output['reference_item_id'] != payload['reference_item_id'] or output['selected_variant'] != payload['selected_variant']:
            raise DomainError('invalid_result', 'Provider gallery SKU does not match input')
    if kind == 'image.generate' and output['request_id'] != request_id:
        raise DomainError('invalid_result', 'Provider request ID does not match dispatch')
    if kind == 'image.qc' and output['image_artifact_id'] != payload['image_artifact_id']:
        raise DomainError('invalid_result', 'QC image does not match input')
    images = output['images'] if kind == 'gallery.collect' else [output['image']] if kind == 'image.generate' else []
    for image in images:
        artifact = client.artifact(image['artifact_id'])
        if artifact['digest'] != image['sha256'] or artifact.get('mime_type') != image['mime_type'] or not artifact.get('data'):
            raise DomainError('invalid_result', 'Image artifact digest/MIME or binary content mismatch')
    return output
