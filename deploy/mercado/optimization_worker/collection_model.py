"""Model settings shared by the collection workers and their capability probes."""
import json


COLLECTION_MODEL = 'gpt-6.1-terra'
COLLECTION_EFFORT = 'medium'


def collection_model_args(model=COLLECTION_MODEL):
    return ['-m', model, '-c', 'model_reasoning_effort=' + json.dumps(COLLECTION_EFFORT)]
