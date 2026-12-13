"""Fetch one content-addressed original with the isolated SDK environment."""
import logging
import re
import sys
import sync


def fetch(client, key, digest):
    if not re.fullmatch(r'production/companies/1/(?:originals|private)/[a-f0-9]{2}/[a-f0-9]{64}\.(?:jpg|png|webp)', key):
        raise ValueError("Unexpected original key")
    if key.split('/')[-1].split('.')[0] != digest:
        raise ValueError("Key digest mismatch")
    body = client.get_object(Bucket=sync.BUCKET, Key=key)['Body'].get_raw_stream()
    try:
        raw = body.read(8388609)
    finally:
        body.close()
    if len(raw) > 8388608 or sync.digest(raw) != digest:
        raise ValueError("Invalid image")
    return raw


if __name__ == '__main__':
    logging.disable(logging.CRITICAL)
    sys.stdout.buffer.write(fetch(sync.client(), *sys.argv[1:]))
