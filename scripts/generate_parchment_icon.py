import os
from PySide6.QtGui import QImage, QPainter, QColor, QPen, QBrush, QLinearGradient, QPolygonF
from PySide6.QtCore import QPointF, Qt

img = QImage(64, 64, QImage.Format_ARGB32)
img.fill(Qt.transparent)

painter = QPainter(img)
painter.setRenderHint(QPainter.Antialiasing)

# Draw an antique Hearthstone parchment scroll
# 1. Main parchment paper body (angled slightly or upright rolled scroll)
# Outer scroll body
grad = QLinearGradient(12, 10, 52, 54)
grad.setColorAt(0.0, QColor("#fef3c7"))
grad.setColorAt(0.4, QColor("#fde68a"))
grad.setColorAt(0.8, QColor("#f59e0b"))
grad.setColorAt(1.0, QColor("#d97706"))

painter.setPen(QPen(QColor("#78350f"), 2.0))
painter.setBrush(QBrush(grad))
# Draw rolled paper sheet
painter.drawRoundedRect(14, 12, 36, 40, 4, 4)

# 2. Top scroll roll
top_grad = QLinearGradient(10, 8, 54, 16)
top_grad.setColorAt(0.0, QColor("#b45309"))
top_grad.setColorAt(0.5, QColor("#fef08a"))
top_grad.setColorAt(1.0, QColor("#92400e"))
painter.setBrush(QBrush(top_grad))
painter.setPen(QPen(QColor("#451a03"), 1.8))
painter.drawRoundedRect(10, 8, 44, 9, 4, 4)

# 3. Bottom scroll roll
bot_grad = QLinearGradient(10, 48, 54, 56)
bot_grad.setColorAt(0.0, QColor("#b45309"))
bot_grad.setColorAt(0.5, QColor("#fef08a"))
bot_grad.setColorAt(1.0, QColor("#92400e"))
painter.setBrush(QBrush(bot_grad))
painter.setPen(QPen(QColor("#451a03"), 1.8))
painter.drawRoundedRect(10, 47, 44, 9, 4, 4)

# 4. Text lines on the parchment
painter.setPen(QPen(QColor("#92400e"), 1.8))
painter.drawLine(20, 24, 44, 24)
painter.drawLine(20, 30, 44, 30)
painter.drawLine(20, 36, 38, 36)

# 5. Red wax seal in the bottom right corner
seal_grad = QLinearGradient(38, 36, 48, 46)
seal_grad.setColorAt(0.0, QColor("#ef4444"))
seal_grad.setColorAt(0.7, QColor("#b91c1c"))
seal_grad.setColorAt(1.0, QColor("#7f1d1d"))
painter.setBrush(QBrush(seal_grad))
painter.setPen(QPen(QColor("#991b1b"), 1.2))
painter.drawEllipse(38, 36, 12, 12)

# Inner seal detail
painter.setPen(QPen(QColor("#fca5a5"), 1.0))
painter.drawArc(40, 38, 8, 8, 45 * 16, 180 * 16)

painter.end()

out_path = r"d:\Hearthstone\deck-tracker\assets\parchment_scroll.png"
img.save(out_path, "PNG")
print(f"Parchment scroll icon generated successfully at: {out_path}")
