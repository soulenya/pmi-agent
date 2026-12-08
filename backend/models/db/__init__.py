"""Export all ORM models so Alembic autogenerate discovers them."""

from models.db.approval import ApprovalIntent
from models.db.assistant import AssistantSuggestion
from models.db.audit import AuditEvent
from models.db.base import Base
from models.db.app_secret import AppSecret
from models.db.brain_archive import BrainConversationArchive
from models.db.briefing import Briefing
from models.db.browser import BrowserBookmark
from models.db.budget import Budget, BudgetFolder, BudgetReference
from models.db.canvas import CanvasEdge, CanvasNode, ProjectCanvas
from models.db.conversation import AgentRun, Conversation, ConversationAttachment, Message
from models.db.device_token import DeviceToken
from models.db.document import Document, DocumentCategory, DocumentChunk
from models.db.document_extraction import DocumentExtraction
from models.db.drive_grant import DriveEditGrant
from models.db.email_draft import EmailDraft
from models.db.feedback import Feedback
from models.db.google import GoogleCredential, GoogleSyncState
from models.db.hub_link import HubLink
from models.db.meeting import MeetingNote
from models.db.notification import Notification
from models.db.erp import ErpConnection
from models.db.finance import BankAccount, BankTransaction, QuickBooksConnection
from models.db.odoo import OdooConnection
from models.db.personal_note import PersonalNote
from models.db.pipeline import PipelineLead, PipelineNote, PipelineStage
from models.db.project_custody import ProjectItemCustody
from models.db.project_link import ProjectLink
from models.db.project_member import ProjectMember
from models.db.push_subscription import PushSubscription
from models.db.regulatory import CAPA, RegulatoryDocument, RegulatoryNode, RiskItem
from models.db.research import ResearchReport, ResearchSource
from models.db.skill import QualityReviewer, Skill, SkillReview, SkillVersion
from models.db.truth_proposal import TruthProposal
from models.db.scheduled_task import ScheduledTask
from models.db.settings import ModelRoutingRule, SystemSetting, UserSetting
from models.db.task import Project, Task, TaskComment, TaskDependency
from models.db.team_chat import TeamChannel, TeamChannelMember, TeamMessage
from models.db.user import User, UserSession
from models.db.workroom import Workroom, WorkroomItem, WorkroomJournalEntry

__all__ = [
    "Base",
    "User",
    "UserSession",
    "BrowserBookmark",
    "GoogleCredential",
    "GoogleSyncState",
    "HubLink",
    "DocumentCategory",
    "Document",
    "DocumentChunk",
    "Conversation",
    "AgentRun",
    "Message",
    "ConversationAttachment",
    "AppSecret",
    "BankAccount",
    "BankTransaction",
    "QuickBooksConnection",
    "BrainConversationArchive",
    "ApprovalIntent",
    "Project",
    "ProjectItemCustody",
    "ProjectLink",
    "ProjectMember",
    "PushSubscription",
    "Task",
    "TaskComment",
    "TaskDependency",
    "TeamChannel",
    "TeamChannelMember",
    "TeamMessage",
    "ProjectCanvas",
    "CanvasNode",
    "CanvasEdge",
    "ResearchReport",
    "ResearchSource",
    "RegulatoryDocument",
    "RiskItem",
    "CAPA",
    "RegulatoryNode",
    "Notification",
    "PersonalNote",
    "Skill",
    "SkillVersion",
    "SkillReview",
    "QualityReviewer",
    "TruthProposal",
    "PipelineLead",
    "PipelineNote",
    "PipelineStage",
    "Briefing",
    "SystemSetting",
    "UserSetting",
    "ModelRoutingRule",
    "AuditEvent",
    "MeetingNote",
    "EmailDraft",
    "Feedback",
    "AssistantSuggestion",
    "ScheduledTask",
    "OdooConnection",
    "ErpConnection",
    "DeviceToken",
    "Workroom",
    "WorkroomItem",
    "WorkroomJournalEntry",
    "Budget",
    "BudgetFolder",
    "BudgetReference",
    "DriveEditGrant",
]
