#!/usr/bin/env python3
"""Explicit offline / removable-media operator key tool. NOT bundled in Core App.

Requires `cryptography`; private keys NEVER stored in BYO state, Crew config,
source ZIP or model-accessible workspace. No online communication.
For reliable human-only authority, use a platform hardware-backed signing
service; this file-key helper alone does not enforce physical user presence.
"""
from __future__ import annotations
import argparse, json, os, sys
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization
DOMAIN=b'KiroBYO:RSI:SSV:ed25519:v1\0'

def canon(x):
    return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--create-key',type=Path)
    p.add_argument('--key',type=Path)
    p.add_argument('--challenge',type=Path)
    a=p.parse_args()
    if a.create_key:
        if a.key or a.challenge: p.error('--create-key must be standalone')
        sk=Ed25519PrivateKey.generate()
        pem=sk.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption())
        fd=os.open(a.create_key,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        try:
            with os.fdopen(fd,'wb') as f: f.write(pem)
        except: a.create_key.unlink(missing_ok=True); raise
        pub=sk.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)
        print('Public key HEX (set outside BYO, in trusted Crew service env):',pub.hex())
        print('IMPORTANT: A file-based signing key does NOT enforce human presence. Protect it offline.')
        return
    if not a.key or not a.challenge: p.error('--key and --challenge are required')
    sk=serialization.load_pem_private_key(a.key.read_bytes(),password=None)
    if not isinstance(sk,Ed25519PrivateKey): raise ValueError('Ed25519 signing key required')
    data=json.loads(a.challenge.read_text(encoding='utf-8'))
    envelope=data['envelope']
    if data.get('signing_domain')!='KiroBYO:RSI:SSV:ed25519:v1': raise ValueError('wrong domain')
    if set(envelope)!={'schema','action','candidate_id','binding_sha256','nonce','issued_at'}:
        raise ValueError('invalid envelope')
    print(json.dumps({'candidate_id':envelope['candidate_id'],'action':envelope['action'],
                      'envelope':envelope,'signature':sk.sign(DOMAIN+canon(envelope)).hex()},
                     ensure_ascii=False,separators=(',',':')))
if __name__=='__main__': main()
