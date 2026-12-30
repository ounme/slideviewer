"""UI mixins extracted from :mod:`slideviewer.mainwindow`."""

from .documents import DocumentsMixin
from .editing import AnnotationEditingMixin
from .object_card import ObjectCardMixin
from .sidebar import SidebarMixin

__all__ = [
    "AnnotationEditingMixin",
    "DocumentsMixin",
    "ObjectCardMixin",
    "SidebarMixin",
]
