"""The company runs as one site: there are no branches to pick any more.

The tables still carry a ``branch_code`` column. Every new record gets ``MAIN_SITE`` and
migration s160 moved the old records to it, so no screen, filter or report needs a branch."""
from typing import Optional

from sqlalchemy.orm import Session

MAIN_SITE = "MAIN"


def main_branch(db: Session):
    from app.auth.models import Branch

    site = db.query(Branch).filter(Branch.branch_code == MAIN_SITE).first()
    if site is None:  # a database built without the migrations
        site = Branch(branch_code=MAIN_SITE, branch_name="Main", active=True)
        db.add(site)
        db.flush()
    return site


def doc_prefix(kind: str, branch_code: Optional[str]) -> str:
    """Start of a document number: ``INV``. Codes other than the main site stay in the number (``INV-X``)."""
    return kind if not branch_code or branch_code == MAIN_SITE else f"{kind}-{branch_code}"
