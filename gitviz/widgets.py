"""Reusable widgets: commit graph view and diff viewer."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontDatabase, QFontMetrics, QPainter, QPainterPath, QPen,
    QSyntaxHighlighter, QTextCharFormat,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QHeaderView, QPlainTextEdit, QStyle, QStyledItemDelegate,
    QStyleOptionViewItem, QTableView,
)

from .gitcore import Commit
from .graph import GraphRow
from .i18n import tr

LANE_COLORS = [
    "#4fc3f7", "#81c784", "#ffb74d", "#ba68c8", "#e57373",
    "#4db6ac", "#f06292", "#aed581", "#7986cb", "#ffd54f",
]
LANE_W = 16
ROW_H = 26
BADGE_COLORS = {
    "head": ("#2e7d32", "#ffffff"),
    "local": ("#388e3c", "#ffffff"),
    "remote": ("#1565c0", "#ffffff"),
    "tag": ("#f9a825", "#202020"),
}
STATUS_COLORS = {
    "M": "#ffb74d", "A": "#81c784", "D": "#e57373", "R": "#4fc3f7",
    "C": "#4fc3f7", "?": "#9e9e9e", "U": "#f06292", "T": "#ffb74d",
}


def lane_color(i: int) -> QColor:
    return QColor(LANE_COLORS[i % len(LANE_COLORS)])


def monospace() -> QFont:
    f = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    f.setPointSize(10)
    return f


# ------------------------------------------------------------------- diff view
class DiffHighlighter(QSyntaxHighlighter):
    def __init__(self, doc):
        super().__init__(doc)

        def fmt(color: str, bg: str | None = None, bold: bool = False) -> QTextCharFormat:
            f = QTextCharFormat()
            f.setForeground(QColor(color))
            if bg:
                f.setBackground(QColor(bg))
            if bold:
                f.setFontWeight(QFont.Weight.Bold)
            return f

        self.add = fmt("#a5d6a7", "#16301a")
        self.rem = fmt("#ef9a9a", "#3a1a1a")
        self.hunk = fmt("#4fc3f7", bold=True)
        self.meta = fmt("#9e9e9e")

    def highlightBlock(self, text: str) -> None:
        if text.startswith(("diff --git", "index ", "--- ", "+++ ", "new file", "deleted file",
                            "similarity", "rename ", "old mode", "new mode", "Binary")):
            self.setFormat(0, len(text), self.meta)
        elif text.startswith("@@"):
            self.setFormat(0, len(text), self.hunk)
        elif text.startswith("+"):
            self.setFormat(0, len(text), self.add)
        elif text.startswith("-"):
            self.setFormat(0, len(text), self.rem)


class DiffView(QPlainTextEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFont(monospace())
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._hl = DiffHighlighter(self.document())
        self.setPlaceholderText(tr("Выберите файл, чтобы увидеть изменения"))

    def show_diff(self, text: str) -> None:
        self.setPlainText(text if text.strip() else tr("(нет изменений для отображения)"))


# ---------------------------------------------------------------- commit graph
class CommitModel(QAbstractTableModel):
    HEADERS = ["Граф", "Описание", "Автор", "Дата", "Хэш"]  # source strings, translated in headerData

    def __init__(self):
        super().__init__()
        self.commits: list[Commit] = []
        self.rows: list[GraphRow] = []
        self.index_of: dict[str, int] = {}

    def set_data(self, commits: list[Commit], rows: list[GraphRow]) -> None:
        self.beginResetModel()
        self.commits, self.rows = commits, rows
        self.index_of = {c.hash: i for i, c in enumerate(commits)}
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.commits)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return tr(self.HEADERS[section])
        return None

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        c = self.commits[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if col == 1:
                return c.subject
            if col == 2:
                return c.author
            if col == 3:
                return datetime.fromtimestamp(c.timestamp).strftime("%Y-%m-%d %H:%M")
            if col == 4:
                return c.short
        elif role == Qt.ItemDataRole.ForegroundRole and col in (2, 3, 4):
            return QBrush(QColor("#9e9e9e"))
        elif role == Qt.ItemDataRole.UserRole:
            return c
        return None


class GraphDelegate(QStyledItemDelegate):
    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget else None
        if style:
            style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

        model: CommitModel = index.model()
        row = model.rows[index.row()]
        commit = model.commits[index.row()]
        r = opt.rect
        painter.save()
        painter.setClipRect(r)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        def pt(lane: int, y: float) -> QPointF:
            return QPointF(r.left() + 8 + lane * LANE_W + LANE_W / 2, r.top() + y * r.height())

        for lane_from, y1, lane_to, y2, color in row.edges:
            pen = QPen(lane_color(color), 2)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            a, b = pt(lane_from, y1), pt(lane_to, y2)
            if lane_from == lane_to:
                painter.drawLine(a, b)
            else:
                path = QPainterPath(a)
                my = (a.y() + b.y()) / 2
                path.cubicTo(QPointF(a.x(), my), QPointF(b.x(), my), b)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(path)

        center = pt(row.col, 0.5)
        is_head = any(ref.kind == "head" for ref in commit.refs)
        painter.setPen(QPen(QColor("#ffffff") if is_head else QColor("#202124"), 2))
        painter.setBrush(QBrush(lane_color(row.color)))
        radius = 6 if is_head else (4 if len(commit.parents) > 1 else 5)
        painter.drawEllipse(center, radius, radius)
        painter.restore()


class SubjectDelegate(QStyledItemDelegate):
    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        opt.text = ""
        style = opt.widget.style() if opt.widget else None
        if style:
            style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

        commit: Commit = index.model().commits[index.row()]
        painter.save()
        painter.setClipRect(opt.rect)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        small = QFont(opt.font)
        small.setPointSizeF(max(opt.font.pointSizeF() - 1, 7))
        small.setBold(True)
        fm = QFontMetrics(small)
        x = opt.rect.left() + 6
        # current branch first, then locals, remotes, tags
        order = {"head": 0, "local": 1, "remote": 2, "tag": 3}
        for ref in sorted(commit.refs, key=lambda rf: order.get(rf.kind, 9)):
            bg, fg = BADGE_COLORS.get(ref.kind, ("#555", "#fff"))
            label = ref.name
            w = fm.horizontalAdvance(label) + 12
            box = QRectF(x, opt.rect.top() + 4, w, opt.rect.height() - 8)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(bg))
            painter.drawRoundedRect(box, 4, 4)
            painter.setFont(small)
            painter.setPen(QColor(fg))
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, label)
            x += w + 4
        painter.setFont(opt.font)
        sel = opt.state & QStyle.StateFlag.State_Selected
        painter.setPen(opt.palette.highlightedText().color() if sel else opt.palette.text().color())
        text_rect = QRect(int(x) + 2, opt.rect.top(), max(opt.rect.right() - int(x) - 4, 0), opt.rect.height())
        elided = QFontMetrics(opt.font).elidedText(text, Qt.TextElideMode.ElideRight, text_rect.width())
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)
        painter.restore()


class GraphView(QTableView):
    commit_selected = Signal(object)          # Commit
    context_requested = Signal(object, object)  # Commit, global QPoint

    def __init__(self, parent=None):
        super().__init__(parent)
        self.model_ = CommitModel()
        self.setModel(self.model_)
        self.setItemDelegateForColumn(0, GraphDelegate(self))
        self.setItemDelegateForColumn(1, SubjectDelegate(self))
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setShowGrid(False)
        self.setAlternatingRowColors(False)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(ROW_H)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        h = self.horizontalHeader()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col, w in ((2, 140), (3, 130), (4, 80)):
            h.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.setColumnWidth(col, w)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context)

    def set_commits(self, commits: list[Commit], rows: list[GraphRow], max_lanes: int) -> None:
        selected = self.selected_commit()
        self.model_.set_data(commits, rows)
        self.setColumnWidth(0, min(max_lanes, 14) * LANE_W + 20)
        if selected:
            self.select_hash(selected.hash, emit=False)

    def selected_commit(self) -> Commit | None:
        idx = self.currentIndex()
        if idx.isValid() and idx.row() < len(self.model_.commits):
            return self.model_.commits[idx.row()]
        return None

    def select_hash(self, h: str, emit: bool = True) -> bool:
        row = self.model_.index_of.get(h)
        if row is None:
            return False
        self.blockSignals(not emit)
        self.selectRow(row)
        self.blockSignals(False)
        self.scrollTo(self.model_.index(row, 1), QAbstractItemView.ScrollHint.PositionAtCenter)
        return True

    def selectionChanged(self, selected, deselected) -> None:
        super().selectionChanged(selected, deselected)
        c = self.selected_commit()
        if c and not self.signalsBlocked():
            self.commit_selected.emit(c)

    def find_next(self, needle: str) -> bool:
        needle = needle.lower().strip()
        if not needle:
            return False
        n = len(self.model_.commits)
        start = self.currentIndex().row() + 1 if self.currentIndex().isValid() else 0
        for k in range(n):
            i = (start + k) % n
            c = self.model_.commits[i]
            if needle in c.subject.lower() or needle in c.author.lower() or c.hash.startswith(needle):
                self.selectRow(i)
                self.scrollTo(self.model_.index(i, 1), QAbstractItemView.ScrollHint.PositionAtCenter)
                return True
        return False

    def _on_context(self, pos) -> None:
        idx = self.indexAt(pos)
        if idx.isValid():
            self.selectRow(idx.row())
            self.context_requested.emit(self.model_.commits[idx.row()], self.viewport().mapToGlobal(pos))
