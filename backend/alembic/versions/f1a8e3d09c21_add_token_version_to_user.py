"""add_token_version_to_user

Revision ID: f1a8e3d09c21
Revises: 0e23e790063c
Create Date: 2026-11-23 08:30:00.000000

Addresses BUG-001: Add TokenVersion column to NGUOI_DUNG table for session invalidation.
NOTE: Phase 3.4.1.2 static review only. DO NOT EXECUTE MIGRATION ON REAL DATABASE.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f1a8e3d09c21'
down_revision: Union[str, Sequence[str], None] = '0e23e790063c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add TokenVersion column to NGUOI_DUNG table with server_default='0'."""
    op.add_column(
        'NGUOI_DUNG',
        sa.Column('TokenVersion', sa.Integer(), nullable=False, server_default='0')
    )


def downgrade() -> None:
    """Remove TokenVersion column from NGUOI_DUNG table."""
    op.drop_column('NGUOI_DUNG', 'TokenVersion')
