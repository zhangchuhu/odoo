"""Offline V5 fixture replay. Inputs contain no URLs, images or credentials."""
import argparse
import json
from pathlib import Path
import sys

if __name__ == '__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from optimization_worker.shein_four_groups import build_groups
from optimization_worker.shein_group_features import normalize_group_features


def replay(data):
    fixtures, result = {}, []
    for entry in data:
        sample = dict(fixtures[entry['extends']] if 'extends' in entry else {}, **entry)
        fixtures[sample['id']] = sample
        facts = [dict(category='visual',name=k,value=v,evidence_ids=['image:1'])
                 for k,v in sample.get('facts',{}).items()]
        try:
            features = normalize_group_features(
                snapshot=dict(garment=sample.get('garment'),search_audience=sample.get('audience')),
                profile=dict(category_code=sample.get('category','dress'),style_codes=[sample.get('style','casual')],
                             selling_point_codes=sample.get('codes',[])),facts=dict(facts=facts),keywords={})
        except ValueError:
            rows, reason = [], 'conflicting_evidence'
        else:
            rows = build_groups(features,sample.get('suggestions'))
            reason = None if any(r['text'] for r in rows) else 'missing_evidence'
        groups = [dict(group=r['group'],text=r['text'],score=r['score'],reason=r['reason'],
                       points=next((c.get('points') for c in r['candidates'] if c['text']==r['text']),None))
                  for r in rows]
        result.append(dict(id=sample['id'],groups=groups,status='waiting' if reason else 'ready',reason=reason,
                           count=sum(bool(row['text']) for row in rows),seconds=None,products=None))
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--offline',action='store_true',required=True)
    parser.add_argument('--fixtures',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args(argv)
    result=replay(json.loads((args.fixtures/'shein_v5.json').read_text()))
    with args.output.open('x') as output:
        json.dump(result,output,ensure_ascii=False,indent=2)


if __name__ == '__main__':
    main()
