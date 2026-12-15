"""渠道接入层：Connector 协议 + Mock/IMAP 实现 + 轮询调度器。"""

from asda_connectors.base import Connector, NormalizedEvent
from asda_connectors.email import ImapEmailConnector, parse_email_message
from asda_connectors.lock import DistributedLock, MemoryLock, PostgresAdvisoryLock
from asda_connectors.mailpit import MailpitConnector
from asda_connectors.mock import MockSpApiConnector
from asda_connectors.production import AmazonSpApiConnector, CarrierTrackingConnector, S3AttachmentStore
from asda_connectors.queue import (
    EventWorker,
    MemoryTaskQueue,
    QueueMessage,
    RedisStreamsTaskQueue,
    TaskQueue,
    create_task_queue,
)
from asda_connectors.scheduler import MemoryCursorStore, PollChannel, PollingScheduler

__all__ = [
    "AmazonSpApiConnector",
    "CarrierTrackingConnector",
    "Connector",
    "DistributedLock",
    "EventWorker",
    "ImapEmailConnector",
    "MailpitConnector",
    "MemoryCursorStore",
    "MemoryLock",
    "MemoryTaskQueue",
    "MockSpApiConnector",
    "NormalizedEvent",
    "PollChannel",
    "PollingScheduler",
    "PostgresAdvisoryLock",
    "QueueMessage",
    "RedisStreamsTaskQueue",
    "S3AttachmentStore",
    "TaskQueue",
    "create_task_queue",
    "parse_email_message",
]
