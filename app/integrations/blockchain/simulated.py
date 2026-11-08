"""Permissioned-ledger adapter.

The simulated provider keeps a hash-chained, Merkle-blocked, signed ledger in the application
database (tables ledger_entries / ledger_blocks). A Hyperledger Fabric / Besu adapter would
implement the same three methods and return the chain's transaction id as `tx_ref`.
"""
from abc import ABC, abstractmethod

from flask import current_app

from app.extensions import db
from app.models.governance import LedgerBlock, LedgerEntry
from app.utils.crypto import sha256_hex, sign, verify_signature
from app.utils.helpers import utcnow

GENESIS = "0" * 64


def merkle_root(hashes: list[str]) -> str:
    if not hashes:
        return GENESIS
    level = list(hashes)
    while len(level) > 1:
        if len(level) % 2:
            level.append(level[-1])
        level = [sha256_hex(level[i] + level[i + 1]) for i in range(0, len(level), 2)]
    return level[0]


def entry_hash(seq, tx_ref, event_type, entity_type, entity_ref, payload_hash, prev_hash, created_at) -> str:
    return sha256_hex("|".join(map(str, (seq, tx_ref, event_type, entity_type, entity_ref, payload_hash, prev_hash,
                                         created_at.isoformat()))))


class LedgerProvider(ABC):
    @abstractmethod
    def anchor(self, event_type: str, entity_type: str, entity_ref: str, payload_hash: str) -> LedgerEntry: ...

    @abstractmethod
    def seal_block(self, force: bool = False) -> LedgerBlock | None: ...

    @abstractmethod
    def verify(self) -> dict: ...


class PermissionedLedger(LedgerProvider):
    name = "simulated"

    def anchor(self, event_type, entity_type, entity_ref, payload_hash):
        last = LedgerEntry.query.order_by(LedgerEntry.seq.desc()).with_for_update().first()
        seq = (last.seq + 1) if last else 1
        prev = last.entry_hash if last else GENESIS
        now = utcnow()
        tx_ref = "0x" + sha256_hex(f"{seq}:{payload_hash}:{now.isoformat()}")[:40]
        e = LedgerEntry(seq=seq, tx_ref=tx_ref, event_type=event_type, entity_type=entity_type,
                        entity_ref=entity_ref, payload_hash=payload_hash, prev_hash=prev, created_at=now)
        e.entry_hash = entry_hash(seq, tx_ref, event_type, entity_type, entity_ref, payload_hash, prev, now)
        db.session.add(e)
        db.session.flush()
        pending = LedgerEntry.query.filter(LedgerEntry.block_id.is_(None)).count()
        if pending >= current_app.config.get("LEDGER_BLOCK_SIZE", 10):
            self.seal_block()
        return e

    def seal_block(self, force=False):
        pending = LedgerEntry.query.filter(LedgerEntry.block_id.is_(None)).order_by(LedgerEntry.seq).all()
        if not pending:
            return None
        last = LedgerBlock.query.order_by(LedgerBlock.height.desc()).first()
        height = (last.height + 1) if last else 1
        prev_hash = last.block_hash if last else GENESIS
        root = merkle_root([e.entry_hash for e in pending])
        now = utcnow()
        bhash = sha256_hex(f"{height}|{prev_hash}|{root}|{len(pending)}|{now.isoformat()}")
        sig, kid = sign(bhash, key_name="ledger")
        block = LedgerBlock(height=height, merkle_root=root, prev_block_hash=prev_hash, block_hash=bhash,
                            signature=sig, signer_key_id=kid, entry_count=len(pending), created_at=now)
        db.session.add(block)
        db.session.flush()
        for e in pending:
            e.block_id = block.id
        db.session.flush()
        return block

    def verify(self):
        problems = []
        prev = GENESIS
        count = 0
        for e in LedgerEntry.query.order_by(LedgerEntry.seq).yield_per(500):
            count += 1
            if e.prev_hash != prev:
                problems.append({"seq": e.seq, "issue": "prev_hash does not link to previous entry"})
            expected = entry_hash(e.seq, e.tx_ref, e.event_type, e.entity_type, e.entity_ref, e.payload_hash,
                                  e.prev_hash, e.created_at)
            if expected != e.entry_hash:
                problems.append({"seq": e.seq, "issue": "entry hash mismatch (record altered)"})
            prev = e.entry_hash
        prev_block = GENESIS
        blocks = 0
        for b in LedgerBlock.query.order_by(LedgerBlock.height):
            blocks += 1
            hashes = [x.entry_hash for x in b.entries]
            if merkle_root(hashes) != b.merkle_root:
                problems.append({"block": b.height, "issue": "Merkle root mismatch"})
            if b.prev_block_hash != prev_block:
                problems.append({"block": b.height, "issue": "block chain link broken"})
            expected = sha256_hex(f"{b.height}|{b.prev_block_hash}|{b.merkle_root}|{b.entry_count}|"
                                  f"{b.created_at.isoformat()}")
            if expected != b.block_hash:
                problems.append({"block": b.height, "issue": "block hash mismatch"})
            if not verify_signature(b.block_hash, b.signature, key_name="ledger"):
                problems.append({"block": b.height, "issue": "block signature invalid"})
            prev_block = b.block_hash
        return {"ok": not problems, "entries": count, "blocks": blocks, "problems": problems}
