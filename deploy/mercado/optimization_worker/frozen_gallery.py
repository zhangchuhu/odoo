"""Final homepage evidence belongs to the task, not the last lease."""
from .domain import canonical_hash, homepage_selection as hp, ranked_history

history_source = ranked_history.history_source
fingerprint = ranked_history.fingerprint
replay = ranked_history.replay


def eligible(record):
    snap = record.get('context',{}).get('snapshot',{}).get('payload',{})
    policy = snap.get('homepage_selection')
    return (snap.get('collection_mode')=='card-only-v1' and hp.enabled(policy)
            and policy.get('proof_version')==2)


def ready(record):
    pending = record.get('collector_pending') or {}
    m = pending.get('result',{}).get('ranking_manifest')
    return (eligible(record) and pending.get('ledger_v1') is True
            and pending.get('candidate_import_v1') is True and hp.enabled(m)
            and m.get('proof_version')==2 and bool(m.get('order'))
            and pending.get('homepage_round',{}).get('final') is True)


def describe(record):
    pending = record['collector_pending']
    binding = dict(record['collector_plan'])
    if (binding.pop('digest')!=canonical_hash(binding) or binding.pop('request_id')!=record['request_id']
            or canonical_hash(pending['data'])!=pending['digest']
            or pending['data']!=record['collector_evidence']):
        raise ValueError('Final plan or evidence changed')
    binding.pop('collector_id')
    manifest = pending['result']['ranking_manifest']
    source = 'odoo-artifact:'+str(pending['artifact_id'])+':sha256:'+pending['digest']
    if (manifest!=pending['data']['v3_observations']['ranking_manifest']
            or source!=pending['result']['evidence'][0]['source']):
        raise ValueError('Final ranking differs from registered observations')
    return dict(source=source,ranking=canonical_hash(manifest),plan=fingerprint(manifest,binding))


def ensure(record,client,claim):
    if not ready(record):
        return
    proposal = describe(record)
    value = client.ranked_checkpoint(claim,record['request_id'],proposal)
    if (value.get('state')!='frozen' or any(value.get(k)!=v for k,v in proposal.items())):
        raise ValueError('rank_order_conflict')
    record['ranked_seal'] = proposal
