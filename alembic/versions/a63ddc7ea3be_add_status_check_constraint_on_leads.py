"""add status check constraint on leads

Revision ID: a63ddc7ea3be
Revises: a8c821dd98b2
Create Date: 2026-12-05 21:35:35.344279

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a63ddc7ea3be'
down_revision: Union[str, Sequence[str], None] = 'a8c821dd98b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_check_constraint(
        "ck_leads_status_valid",
        "leads",
        "status IN ('new', 'contacted', 'qualified', 'converted', 'rejected')",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint("ck_leads_status_valid", "leads", type_="check")
