"""Royal Edition v1.0.1 GUI for PPU Block Manager, built with PySide6.

No Tkinter, COM, or Windows-only API. Heavy DXF jobs run in QThread, with
all widgets updated only on the GUI thread via Qt signals.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal, Slot
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QScrollArea, QTabWidget, QVBoxLayout, QWidget,
)

from .build import generate, scan, batch_generate
from .model import Config


STYLE = r'''
QMainWindow, QWidget#root { background: #0e1025; color: #f3efff; }
QWidget { color: #ebe6fb; font-family: "Segoe UI"; font-size: 12px; }
QFrame#panel { background: #1a1b38; border: 1px solid #393257; border-radius: 16px; }
QFrame#hero { background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #4d226e, stop:0.55 #34215f, stop:1 #102d4c);
               border: 1px solid #8d64a9; border-radius: 18px; }
QLabel#headline { font-size: 28px; font-weight: 750; color: #fff3fd; }
QLabel#subtitle { color: #d2c6e9; font-size: 13px; }
QLabel#caption { color: #ab9fcb; font-size: 11px; }
QLabel#gold { color: #f1c76a; font-size: 12px; font-weight: bold; }
QLabel#field { color: #e6def7; font-weight: 600; }
QLineEdit { background: #11152e; border: 1px solid #51436d; border-radius: 9px;
            padding: 10px 12px; selection-background-color: #7b40ba; }
QLineEdit:focus { border: 1px solid #ce9dfc; }
QPushButton { background: #2f2851; border: 1px solid #564876; border-radius: 9px;
              padding: 10px 17px; font-weight: 650; }
QPushButton:hover { background: #45346d; border-color: #ae89de; }
QPushButton:disabled { background: #22243a; color: #857f9c; }
QPushButton#primary { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #7440af, stop:1 #553bb3);
                      border: 1px solid #b88be5; color: #ffffff; }
QPushButton#primary:hover { background: #8756ca; }
QPushButton#emerald { background: #064f48; color: #e4fff7; border: 1px solid #27b999; }
QPushButton#emerald:hover { background: #087464; }
QTabWidget::pane { border: none; background: #0e1025; }
QScrollArea, QWidget#page { background: #0e1025; border: none; }
QTabBar::tab { background: #201e3e; color: #bdb0dc; padding: 12px 24px;
                border-radius: 9px; margin-right: 5px; }
QTabBar::tab:selected { background: #50337b; color: #ffffff; }
QPlainTextEdit { background: #0b122a; border: 1px solid #383a5b;
                 border-radius: 10px; padding: 10px; color: #9ee6d1;
                 font-family: Consolas, monospace; font-size: 11px; }
QCheckBox { spacing: 10px; }
QCheckBox::indicator { width: 27px; height: 27px; }
QProgressBar { background: #22243d; border: 0px; border-radius: 5px; height: 8px; }
QProgressBar::chunk { background: #26c9a1; border-radius: 5px; }
'''



def gem_checkbox_style() -> str:
    """Ship SVG gems with the app so Qt renders crisp check states at any DPI.

    Native QCheckBox semantics, focus, keyboard and signals are retained; only
    the indicator artwork changes (emerald checked, ruby unchecked).
    """
    assets = Path(__file__).resolve().parent / 'assets'
    emerald = (assets / 'emerald.svg').as_posix()
    ruby = (assets / 'ruby.svg').as_posix()
    return f"""
        QCheckBox {{ spacing: 11px; font-weight: 600; color: #f0eaff; }}
        QCheckBox::indicator {{ width: 27px; height: 27px; }}
        QCheckBox::indicator:checked {{ image: url("{emerald}"); }}
        QCheckBox::indicator:unchecked {{ image: url("{ruby}"); }}
        QCheckBox:focus {{ color: #f1c76a; }}
    """


class Job(QObject):
    line = Signal(str)
    failure = Signal(str)
    finished = Signal()

    def __init__(self, action, args):
        super().__init__()
        self.action = action
        self.args = args

    @Slot()
    def run(self):
        try:
            if self.action == 'scan':
                path, cfg = self.args
                rows = scan(path, cfg)
                self.line.emit(f'Диагностика: {len(rows)} строк спецификации')
                for row in rows[:50]:
                    self.line.emit(f'  {row.table} / {row.number}: {row.text}')
            elif self.action == 'build':
                src, dest, shapes, cfg = self.args
                nrows, nfound, made, issues = generate(src, cfg, dest, shapes)
                self.line.emit(f'СТРОК: {nrows} · ПОЗИЦИЙ ППУ: {nfound} · '
                               f'БЛОКОВ: {len({p.part_id for p in made})} · '
                               f'ЭКЗЕМПЛЯРОВ: {sum(p.quantity for p in made)}')
                if made: self.line.emit('ГОТОВО: ' + str(dest))
                for p in made:
                    self.line.emit(f'ID{p.part_id}  →  {p.layer_name}  × {p.quantity}')
                    if p.warning: self.line.emit('   ! ' + p.warning)
                for issue in issues:
                    self.line.emit(f'ОШИБКА {issue.table}:{issue.row} — {issue.reason}')
            elif self.action == 'bom':
                from .royal_bom.integration import run_pipeline
                opts = self.args[0]
                out, manifest = run_pipeline(**opts, log=self.line.emit)
                self.line.emit(f'✓ ППУ: {manifest["blocks"]} ID / {manifest["instances"]} шт.')
                for warning in manifest['warnings'][:40]:
                    self.line.emit('⚠ ' + warning)
                self.line.emit('✓ DXF: ' + str(out))
            elif self.action == 'batch':
                src, dst, cfg, recursive = self.args
                def on_progress(item):
                    self.line.emit(f'[{item.status}] {item.source.name}'
                                   + (f' → {item.blocks} блоков / {item.instances} шт.' if item.destination else ''))
                    for msg in item.issues: self.line.emit('    ' + msg)
                    for msg in item.notes: self.line.emit('    [ПРОВЕРИТЬ СП] ' + msg)
                result = batch_generate(src, cfg, dst, recursive=recursive, progress=on_progress)
                self.line.emit('ПАКЕТ ГОТОВ: ' + repr(dict(Counter(x.status for x in result))))
        except Exception as exc:
            self.failure.emit(f'{type(exc).__name__}: {exc}')
        finally:
            self.finished.emit()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('PPU Block Manager · Royal Edition · SP Compound Colors v0.3.1')
        self.resize(1050, 900)
        self.setMinimumSize(820, 700)
        self.setStyleSheet(STYLE)
        self.thread = None
        self.job = None
        self.action_buttons = []
        self._ui()

    def _panel(self, layout, title, subtitle=''):
        panel = QFrame(objectName='panel')
        layout.addWidget(panel)
        inner = QVBoxLayout(panel)
        inner.setContentsMargins(22, 20, 22, 20)
        inner.setSpacing(12)
        label = QLabel(title)
        label.setStyleSheet('font-size: 16px; font-weight: 750; color: #f0d4ff;')
        inner.addWidget(label)
        if subtitle:
            note = QLabel(subtitle, objectName='caption')
            note.setWordWrap(True)
            inner.addWidget(note)
        return inner

    def _field(self, layout, label, picker='file'):
        name = QLabel(label, objectName='field')
        layout.addWidget(name)
        box = QHBoxLayout()
        input_ = QLineEdit()
        input_.setPlaceholderText('Укажи путь…')
        box.addWidget(input_, 1)
        button = QPushButton('ОБЗОР  ···')
        button.setFixedWidth(127)
        box.addWidget(button)
        layout.addLayout(box)
        def browse():
            if picker=='dir': p = QFileDialog.getExistingDirectory(self, label, input_.text())
            elif picker=='save': p, _ = QFileDialog.getSaveFileName(self, label, input_.text(), 'AutoCAD DXF (*.dxf)')
            elif picker=='json': p, _ = QFileDialog.getOpenFileName(self, label, input_.text(), 'JSON (*.json)')
            elif picker=='asm': p, _ = QFileDialog.getOpenFileName(self, label, input_.text(), 'Solid Edge ASM (*.asm)')
            else: p, _ = QFileDialog.getOpenFileName(self, label, input_.text(), 'AutoCAD DXF (*.dxf)')
            if p: input_.setText(p)
        button.clicked.connect(browse)
        return input_

    def _btn(self, label, variant, callback):
        button = QPushButton(label, objectName=variant)
        button.clicked.connect(callback)
        self.action_buttons.append(button)
        return button

    def _ui(self):
        root = QWidget(objectName='root')
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(24,24,24,20)
        outer.setSpacing(14)
        hero = QFrame(objectName='hero')
        hero_layout = QVBoxLayout(hero)
        hero_layout.setContentsMargins(26,20,26,20)
        hero_layout.addWidget(QLabel('PPU  /  ROYAL EDITION', objectName='gold'))
        hero_layout.addWidget(QLabel('Block Manager  +  ASM Bridge', objectName='headline'))
        hero_layout.addWidget(QLabel('Solid Edge ASM / BOM JSON / DXF → блоки ППУ  •  PySide6', objectName='subtitle'))
        outer.addWidget(hero)
        tabs = QTabWidget()
        outer.addWidget(tabs)
        single = QWidget(objectName="page"); batch = QWidget(objectName="page"); assembly = QWidget(objectName="page")
        sscroll = QScrollArea()
        sscroll.setWidgetResizable(True)
        sscroll.setFrameShape(QFrame.NoFrame)
        sscroll.setWidget(single)
        bscroll = QScrollArea()
        bscroll.setWidgetResizable(True)
        bscroll.setFrameShape(QFrame.NoFrame)
        bscroll.setWidget(batch)
        tabs.addTab(sscroll, '◇   Один проект')
        tabs.addTab(bscroll, '▣   Пакетная обработка')
        ascroll = QScrollArea()
        ascroll.setWidgetResizable(True)
        ascroll.setFrameShape(QFrame.NoFrame)
        ascroll.setWidget(assembly)
        tabs.addTab(ascroll, '♜   ASM → ППУ · эксперимент')
        sl = QVBoxLayout(single); bl = QVBoxLayout(batch); al = QVBoxLayout(assembly)
        sl.setContentsMargins(2,14,2,0); bl.setContentsMargins(2,14,2,0); al.setContentsMargins(2,14,2,0)
        singles = self._panel(sl,'Один проект','На выходе — чистый DXF с рамкой, заголовком сборки и группами деталей.')
        self.source = self._field(singles, 'Спецификация DXF')
        self.shapes = self._field(singles, 'Папка фигурных деталей', 'dir')
        self.output = self._field(singles, 'Файл результата DXF', 'save')
        self.source.textChanged.connect(self._autofill_single)
        buttons = QHBoxLayout()
        buttons.addWidget(self._btn('◉  ДИАГНОСТИКА','emerald', self._scan))
        buttons.addWidget(self._btn('✦  СОЗДАТЬ ДЕТАЛИ','primary',self._build))
        buttons.addStretch()
        singles.addLayout(buttons)
        sl.addStretch()
        batches = self._panel(bl,'Пакетная обработка','Каждая спецификация получает отдельный DXF. Чертежи профилей используются как источники контуров.')
        self.batch_source = self._field(batches, 'Каталог проектов', 'dir')
        self.batch_output = self._field(batches, 'Каталог результатов', 'dir')
        self.batch_source.textChanged.connect(self._autofill_batch)
        self.recursive = QCheckBox('Включая вложенные папки')
        self.recursive.setStyleSheet(gem_checkbox_style())
        self.recursive.setChecked(True)
        batches.addWidget(self.recursive)
        batches.addWidget(self._btn('✦  ОБРАБОТАТЬ ВСЕ DXF','primary',self._batch))
        bl.addStretch()
        integrate = self._panel(al, 'ASM → ППУ · Royal Bridge v0.2',
            'ОДИН проект. Либо исходная ASM (нужен Solid Edge), либо готовый BOM JSON (без CAD). '
            'Оригинальные файлы не меняем; недоказанную геометрию блокируем.')
        self.asm_source = self._field(integrate, 'Исходная сборка ASM (или оставь пустым)', 'asm')
        self.bom_json = self._field(integrate, 'Готовый bom_inspection.json (или оставь пустым)', 'json')
        self.bom_root = self._field(integrate, 'Защищённый каталог Чертеж2', 'dir')
        self.bom_workspace = self._field(integrate, 'ВНЕШНЯЯ рабочая папка для результатов', 'dir')
        self.bom_inventory = self._field(integrate, 'inventory.json — индекс DFT (необязательно)', 'json')
        self.bom_geometry = self._field(integrate, 'Папка с DXF контуров (необязательно)', 'dir')
        self.bom_control = self._field(integrate, 'Контрольная РАЗВЁРНУТАЯ DXF (необязательно, только для сверки)')
        self.bom_autoexport = QCheckBox('Экспортировать найденные в inventory DFT → DXF (только копии)')
        self.bom_autoexport.setStyleSheet(gem_checkbox_style())
        self.bom_autoexport.setChecked(True)
        integrate.addWidget(self.bom_autoexport)
        self.bom_assume_rect = QCheckBox('ТЕСТ: допустить прямоугольники без подтверждения формы (НЕ для производства)')
        self.bom_assume_rect.setStyleSheet(gem_checkbox_style())
        integrate.addWidget(self.bom_assume_rect)
        self.bom_acl = QCheckBox('Подтверждаю права Windows ТОЛЬКО НА ЧТЕНИЕ для ВСЕХ исходных ASM/DFT/PAR')
        self.bom_acl.setStyleSheet(gem_checkbox_style())
        integrate.addWidget(self.bom_acl)
        self.bom_edgeclosed = QCheckBox('Подтверждаю: Solid Edge закрыт (для COM)')
        self.bom_edgeclosed.setStyleSheet(gem_checkbox_style())
        integrate.addWidget(self.bom_edgeclosed)
        integrate.addWidget(self._btn('♜   ПОСТРОИТЬ ППУ ИЗ ASM / JSON', 'primary', self._bom))
        al.addStretch()
        extra = self._panel(outer,'Настройки','По умолчанию используются исходные цвета и имена слоёв Pron.dxf.')
        setting_row = QHBoxLayout()
        def compact_field(label, picker):
            lay = QVBoxLayout()
            value = self._field(lay,label,picker)
            setting_row.addLayout(lay,1)
            return value
        self.config_path = compact_field('Конфигурация JSON · необязательно','json')
        self.palette_path = compact_field('Шаблон слоёв DXF · необязательно','file')
        extra.addLayout(setting_row)
        log_title = QHBoxLayout()
        log_title.addWidget(QLabel('ЖУРНАЛ ОБРАБОТКИ',objectName='gold'))
        log_title.addStretch()
        self.status = QLabel('ГОТОВ К РАБОТЕ',objectName='caption')
        log_title.addWidget(self.status)
        outer.addLayout(log_title)
        self.progress = QProgressBar()
        self.progress.setRange(0,1)
        self.progress.setValue(0)
        outer.addWidget(self.progress)
        self.log = QPlainTextEdit(readOnly=True)
        self.log.setMinimumHeight(110)
        outer.addWidget(self.log, 1)
        self._log('◆ Royal Edition. Материал → толщина → группы; рамка и разделители как в Pron.dxf.')
        self._log('◆ DXF-режим без COM. ASM Bridge использует COM только для чтения сборки и экспорта DFT-копий.')
        self._log('◆ СП v0.3: внешние замкнутые контуры вне рамки, 20 мм между ними; внутренние линии пунктиром НЕ ДЛЯ РЕЗКИ.')
        self._log('◆ РЕЖИМ АПРОБАЦИИ: проверь каждый СП перед выдачей на станок.')

    def _autofill_single(self):
        p = Path(self.source.text().strip())
        if p.is_file():
            if not self.shapes.text(): self.shapes.setText(str(p.parent))
            if not self.output.text(): self.output.setText(str(p.with_name(p.stem+'_PPU.dxf')))

    def _autofill_batch(self):
        p = Path(self.batch_source.text().strip())
        if p.is_dir() and not self.batch_output.text(): self.batch_output.setText(str(p/'_PPU_output'))

    def _config(self):
        cfg = Config.load(self.config_path.text().strip() or None)
        if self.palette_path.text().strip(): cfg.layer_template = self.palette_path.text().strip()
        return cfg

    def _log(self, msg): self.log.appendPlainText(msg)

    def closeEvent(self, event):
        if self.thread is not None and self.thread.isRunning():
            QMessageBox.information(self, 'PPU Manager',
                                    'Дождись завершения генерации DXF перед закрытием.')
            event.ignore()
            return
        event.accept()

    def _run(self, action, args):
        if self.thread and self.thread.isRunning(): return
        self.thread = QThread(self)
        self.job = Job(action, args)
        self.job.moveToThread(self.thread)
        self.thread.started.connect(self.job.run)
        self.job.line.connect(self._log)
        self.job.failure.connect(self._failure)
        self.job.finished.connect(self.thread.quit)
        self.job.finished.connect(self.job.deleteLater)
        self.thread.finished.connect(self.thread.deleteLater)
        self.thread.finished.connect(self._done)
        for b in self.action_buttons: b.setEnabled(False)
        self.status.setText('ОБРАБОТКА…')
        self.progress.setRange(0,0)
        self.thread.start()

    def _done(self):
        for b in self.action_buttons: b.setEnabled(True)
        self.status.setText('ГОТОВО')
        self.progress.setRange(0,1)
        self.progress.setValue(1)
        self.thread = None
        self.job = None

    def _failure(self, msg):
        self._log('ОШИБКА: ' + msg)
        QMessageBox.critical(self,'Ошибка PPU Manager', msg)

    def _scan(self):
        p = Path(self.source.text().strip())
        if not p.is_file(): return self._failure('Выбери исходную спецификацию DXF.')
        try: self._run('scan',(p,self._config()))
        except Exception as exc: self._failure(str(exc))

    def _build(self):
        src = Path(self.source.text().strip()); out = Path(self.output.text().strip())
        if not src.is_file() or not out.suffix.lower()=='.dxf':
            return self._failure('Укажи входной DXF и выходной путь *.dxf.')
        try: self._run('build',(src,out,Path(self.shapes.text()) if self.shapes.text().strip() else None,self._config()))
        except Exception as exc: self._failure(str(exc))

    def _bom(self):
        asm = self.asm_source.text().strip()
        inspection = self.bom_json.text().strip()
        if bool(asm) == bool(inspection):
            return self._failure('Укажи ОДИН источник: ASM или BOM JSON (не оба).')
        if not self.bom_root.text().strip() or not self.bom_workspace.text().strip():
            return self._failure('Укажи защищённый Чертеж2 и внешнюю рабочую папку.')
        try:
            opts = {
                'source_asm': Path(asm) if asm else None,
                'inspection_json': Path(inspection) if inspection else None,
                'protected_root': Path(self.bom_root.text().strip()),
                'workspace': Path(self.bom_workspace.text().strip()),
                'geometry_dir': Path(self.bom_geometry.text().strip()) if self.bom_geometry.text().strip() else None,
                'inventory_json': Path(self.bom_inventory.text().strip()) if self.bom_inventory.text().strip() else None,
                'control_dxf': Path(self.bom_control.text().strip()) if self.bom_control.text().strip() else None,
                'auto_export_dft': self.bom_autoexport.isChecked(),
                'allow_unknown_rectangles': self.bom_assume_rect.isChecked(),
                'os_readonly_confirmed': self.bom_acl.isChecked(),
                'edge_closed_confirmed': self.bom_edgeclosed.isChecked(),
                'config': self._config(),
            }
            if self.bom_assume_rect.isChecked():
                answer = QMessageBox.warning(self, 'Только тест!',
                    'Вы разрешили строить неподтверждённые прямоугольники!\n'
                    'Такой DXF НЕЛЬЗЯ передавать в производство. Продолжить?',
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                if answer != QMessageBox.Yes:
                    return
            self._run('bom', (opts,))
        except Exception as exc:
            self._failure(str(exc))

    def _batch(self):
        folder = Path(self.batch_source.text().strip())
        if not folder.is_dir(): return self._failure('Выбери каталог с DXF.')
        try:
            dst = Path(self.batch_output.text()) if self.batch_output.text().strip() else None
            self._run('batch',(folder,dst,self._config(),self.recursive.isChecked()))
        except Exception as exc: self._failure(str(exc))


def main():
    import sys
    app = QApplication(sys.argv)
    app.setStyle('Fusion')
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__=='__main__':
    main()
