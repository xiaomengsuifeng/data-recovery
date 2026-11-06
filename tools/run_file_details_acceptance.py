"""Native scroll/copy/keyboard checks on synthetic metadata; no recovery I/O."""
import argparse
import json
import os
from pathlib import Path
import sys
import traceback

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from run_desktop_soak import digest, module_provenance, require, snapshot_inputs
else:
    from .run_desktop_soak import digest, module_provenance, require, snapshot_inputs


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--package', type=Path)
    parser.add_argument('--scale', type=float, choices=(1, 1.25, 1.5, 2), default=1)
    args = parser.parse_args(argv)
    output = args.output.resolve()
    package = args.package.resolve() if args.package else None
    if package and (Path(sys.executable).resolve() != package / 'runtime/python.exe'
                    or output.is_relative_to(package)):
        parser.error('Use the selected package interpreter and keep evidence outside it')
    output.mkdir(parents=True, exist_ok=False)
    source = package / 'src' if package else ROOT / 'src'
    if not package:
        sys.path.insert(0, str(source))
    os.environ.update(QT_QPA_PLATFORM='windows', QT_ENABLE_HIGHDPI_SCALING='0', QT_SCALE_FACTOR=str(args.scale))
    for name in ('QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH', 'QT_SCREEN_SCALE_FACTORS'):
        os.environ.pop(name, None)
    record = dict(status='failed', package=str(package) if package else None,
                  executable=str(Path(sys.executable).resolve()), scale=args.scale,
                  physical_media_tested=False, tool_sha256=digest(__file__))
    window = app = saved = None
    before = snapshot_inputs(source, package)
    try:
        from PySide6.QtCore import QCoreApplication, QEvent, QMimeData, QPoint, Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication, QScrollArea
        from recovery_desktop.app import RecoveryWindow, STYLE
        app = QApplication([])
        app.setStyle('Fusion')
        app.setStyleSheet(STYLE)
        saved = QMimeData()
        original = app.clipboard().mimeData()
        if original:
            for mime in original.formats():
                saved.setData(mime, original.data(mime))
        record['qt_platform'] = app.platformName()
        require(record['qt_platform'] == 'windows', 'Native Windows Qt required')
        record['screens'] = [dict(name=s.name(), geometry=s.geometry().getRect(), dpr=s.devicePixelRatio())
                             for s in app.screens()]
        window = RecoveryWindow()
        window.show()
        QTest.qWait(100)
        name = '完整名称-👩🏽\u200d💻e\u0301-<&>-' + 'a' * 4096 + '-末尾.txt'
        path = '/很长的中文目录/' * 600 + name
        window.load_report('synthetic', dict(status='scanned', source=dict(path='no-disk-access.img'),
                           candidates=[dict(id='a' * 24, inode='65-128-1', kind='file', size=7,
                                            original_path=path, observed_path=path)]))
        window.table.setCurrentIndex(window.proxy.index(0, 1))
        QTest.qWait(100)  # Let metadata and nested scroll-area layouts settle.
        parent = window.file_details_button.parentWidget()
        while parent:
            if isinstance(parent, QScrollArea):
                parent.ensureWidgetVisible(window.file_details_button)
                app.processEvents()
            parent = parent.parentWidget()
        QTest.qWait(100)
        require(window.grab().save(str(output / 'results.png')), 'Cannot save result screenshot')
        require(window.file_details_button.visibleRegion().contains(window.file_details_button.rect().center()),
                'Details button not reachable')
        QTest.mouseClick(window.file_details_button, Qt.MouseButton.LeftButton)
        QTest.qWait(100)
        dialog = window.details_dialog
        require(dialog is not None and dialog.isVisible(), 'Details button did not open dialog')
        record['actual_dpr'] = dialog.devicePixelRatioF()
        require(record['actual_dpr'] == args.scale, 'Scale differs from requested DPR')
        available = dialog.screen().availableGeometry()
        require(available.contains(dialog.frameGeometry()), 'Details window exceeds screen')
        require(dialog.grab().save(str(output / 'details-start.png')), 'Cannot save details screenshot')
        for field, expected in ((dialog.name_text, name), (dialog.path_text, path)):
            require(field.toPlainText() == expected, 'Metadata text changed')
            require(field.horizontalScrollBar().maximum() > 0, 'Missing horizontal scrolling')
            field.setFocus()
            QTest.keyClick(field, Qt.Key.Key_End, Qt.KeyboardModifier.ControlModifier)
            QTest.qWait(20)
            require(field.textCursor().atEnd() and field.horizontalScrollBar().value() > 0,
                    'Keyboard did not scroll to metadata end')
        record['scroll_reached_end'] = True
        require(dialog.grab().save(str(output / 'details-end.png')), 'Cannot save end screenshot')
        for control, expected in ((dialog.copy_name, name), (dialog.copy_path, path)):
            require(control.visibleRegion().contains(control.rect().center()), 'Copy button clipped')
            QTest.mouseClick(control, Qt.MouseButton.LeftButton)
            require(app.clipboard().text() == expected, 'Copy altered metadata')
        record['copy_exact'] = True
        record['screen_moves'] = []
        if len(app.screens()) > 1:
            for screen in app.screens():
                geometry = screen.availableGeometry()
                dialog.windowHandle().setScreen(screen)
                dialog.move(geometry.topLeft() + QPoint(24, 24))
                QTest.qWait(150)
                require(dialog.screen() == screen and geometry.contains(dialog.frameGeometry()),
                        'Details window did not fit target screen')
                record['screen_moves'].append(screen.name())
        record['physical_multi_monitor_tested'] = len(record['screen_moves']) > 1
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        app.processEvents()
        require(window.details_dialog is None, 'Escape did not close details')
        record['keyboard_close'] = True
        record['module_paths'] = module_provenance(dict(sys.modules), source, package)
        record['status'] = 'passed'
    except Exception:
        record['error'] = traceback.format_exc()
    finally:
        if window is not None:
            window.close()
            window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
        if saved is not None:
            app.clipboard().setMimeData(saved)
        record['inputs_unchanged'] = before == snapshot_inputs(source, package)
        if not record['inputs_unchanged']:
            record.update(status='failed', integrity_error='Application/package inputs changed')
        (output / 'acceptance.json').write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({key: record.get(key) for key in ('status', 'error', 'actual_dpr', 'physical_multi_monitor_tested')},
                     ensure_ascii=False))
    return 0 if record['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
