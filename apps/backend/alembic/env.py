import os
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

sys.path.append(
    os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..")
    )
)

from database.base import Base
from database.config.config import settings
from database.models import *  # noqa: F401,F403,E402
from database.models.iveri_allocation import IVeriAllocationReservation  # noqa: F401,E402
from database.models.employer_payroll import (  # noqa: F401,E402
    EmployerPayrollAccount,
    EmployerPayrollCycle,
    EmployerPayrollDeduction,
    EmployerPayrollEmployee,
)
from database.models.credit_committee import (  # noqa: F401,E402
    CreditCommitteeCase,
    CreditCommitteeCondition,
    CreditCommitteeEvent,
    CreditCommitteeVote,
    UnderwritingAssessment,
)
from database.models.collection_automation import (  # noqa: F401,E402
    CollectionAutomationRun,
    CollectionTreatmentPolicy,
    CollectionWorkItem,
)
from database.models.portfolio_risk import (  # noqa: F401,E402
    PortfolioRiskRun,
    PortfolioRiskSnapshot,
)
from database.models.reconciliation import (  # noqa: F401,E402
    ReconciliationBatch,
    ReconciliationEvent,
    ReconciliationLine,
)
from database.models.ai_intelligence import (  # noqa: F401,E402
    AIIntelligenceGuardrailEvent,
    AIIntelligenceInsight,
    AIIntelligenceRun,
)
from database.models.predictive_intelligence import (  # noqa: F401,E402
    PredictiveCashflowForecast,
    PredictiveIntelligenceRun,
    PredictiveLoanSignal,
)
from database.models.credit_loss_provisioning import (  # noqa: F401,E402
    CreditLossProvisionLine,
    CreditLossProvisionPolicy,
    CreditLossProvisionRun,
)
from database.models.company_operations_phase1 import (  # noqa: F401,E402
    CRMRelationshipCase,
    CollateralAsset,
    ComplaintCase,
    CompanyOperationEvent,
    LegalRecoveryMatter,
)
from database.models.company_operations_phase2 import (  # noqa: F401,E402
    CompanyBudgetLine,
    CompanyBudgetPlan,
    InternalAuditEngagement,
    InternalAuditFinding,
    ProcurementRequest,
    ProcurementVendor,
)


config = context.config
config.set_main_option(
    "sqlalchemy.url",
    settings.database_url.replace("%", "%%"),
)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=settings.database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
