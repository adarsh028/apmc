"""All models are imported here so SQLAlchemy/Alembic see the full schema."""
from app.models.admin import (  # noqa: F401
    AuditLog,
    BackupRecord,
    Document,
    DocumentAccess,
    IdSequence,
    IntegrationLog,
    JobRun,
    ReportRecord,
    SystemSetting,
)
from app.models.apmc import (  # noqa: F401
    Apmc,
    ApprovalRule,
    Department,
    FeeConfig,
    Gate,
    InspectionSchedule,
    MarketSetting,
    MarketYard,
    SourceLocation,
    Warehouse,
)
from app.models.auction import Auction, AuctionStatus, Bid, ProxyBid  # noqa: F401
from app.models.buyer import Buyer, BuyerLedgerEntry  # noqa: F401
from app.models.commodity import Commodity, Grade, GradeSpec, QualityParameter, Variety  # noqa: F401
from app.models.farmer import BankAccount, CropRecord, Farmer, Landholding  # noqa: F401
from app.models.governance import (  # noqa: F401
    ComplianceCheck,
    ComplianceRule,
    FraudAlert,
    Grievance,
    GrievanceNote,
    LedgerBlock,
    LedgerEntry,
    Notification,
    NotificationPreference,
    NotificationTemplate,
    RegulatoryAudit,
    RiskScore,
    ShowCauseNotice,
)
from app.models.identity import ApiKey, OtpChallenge, RolePermission, User, UserSession  # noqa: F401
from app.models.kyc import ConsentRecord, KycIdType, KycRegistryRecord, KycVerification  # noqa: F401
from app.models.payment import Payment, PaymentEvent, ReconciliationRun, Refund, Settlement  # noqa: F401
from app.models.produce import LotStatus, LotStatusHistory, ProduceLot  # noqa: F401
from app.models.quality import Inspection, InspectionReading, LabTest, QualityAppeal, WeighbridgeTicket  # noqa: F401
from app.models.sale import Invoice, SaleAmendment, SaleOrder, SaleStatus, SaleStatusHistory  # noqa: F401
from app.models.seal import Seal, SealEvent, SealScan, SealStatus  # noqa: F401
from app.models.shipment import Delivery, Shipment, ShipmentEvent, ShipmentStatus, TrackingPoint  # noqa: F401
from app.models.transport import AvailabilitySlot, Driver, Transporter, Vehicle  # noqa: F401
from app.models.yard import (  # noqa: F401,E402
    AgentLocation,
    AgentStatus,
    CommissionAgent,
    CustodyHistory,
    InwardGatePass,
    InwardItem,
    InwardStatus,
    YardLocation,
    YardLot,
    YardLotStatus,
)
from app.models.yard_ledger import (  # noqa: F401,E402
    IdempotencyKey,
    InventoryBalance,
    InventoryTransaction,
    StockAdjustment,
)
