"""Replay only archived observations, without accessing a browser or submitting results."""
import argparse
import json
from collections import Counter
from replay_dress_components import load_evidence
from optimization_worker.domain import visual_ranking as vr, canonical_hash
from optimization_worker.search_term_metrics import archived_search


def replay(source, entries):
    missing, reasons = Counter(), Counter()
    unique = {}
    for entry in entries:
        unique.setdefault(entry['identity'],entry)
    for entry in unique.values():
        features = [{k:v for k,v in raw.items() if k in vr.OPTIONS}
                    for raw in (source['source'],entry['candidate'])]
        score=vr.score_dress(*features,{},entry['result']['level'])
        missing.update(key for key,value in score['parts'].items() if value['status']=='unknown')
        reasons.update(score['reasons'])
    return dict(unique=len(unique),unknown=dict(missing),reasons=dict(reasons),
                missing_rate={k:round(v/len(unique),4) for k,v in missing.items()},
                evidence_digest=canonical_hash([source,unique]))


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--task',type=int,required=True)
    p.add_argument('--epoch',type=int,required=True)
    p.add_argument('--read-only',action='store_true',required=True)
    p.add_argument('--directory',default='.local/optimization-codex-worker')
    args=p.parse_args()
    with archived_search(args.directory,args.task,args.epoch) as (db,scope,record,_):
        print(json.dumps(replay(*load_evidence(db,scope,record)),sort_keys=True))
