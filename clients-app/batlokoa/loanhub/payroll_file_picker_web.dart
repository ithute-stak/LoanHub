import 'dart:async';
import 'dart:js_interop';

import 'package:web/web.dart' as web;

import 'payroll_document.dart';

/// Only an explicitly injected, approved review workflow may invoke this
/// from a user gesture. It never uploads, caches or previews the selection.
Future<PayrollDocument?> choosePayrollDocument(PayrollDocumentKind kind) async {
  final input = web.HTMLInputElement()
    ..type = 'file'
    ..accept = 'application/pdf,image/jpeg,image/png'
    ..multiple = false;
  input.style.display = 'none';
  final selected = Completer<web.File?>();
  final change = ((web.Event _) {
    if (!selected.isCompleted) selected.complete(input.files?.item(0));
  }).toJS;
  final cancel = ((web.Event _) {
    if (!selected.isCompleted) selected.complete(null);
  }).toJS;
  input.addEventListener('change', change);
  input.addEventListener('cancel', cancel);
  try {
    web.document.body!.appendChild(input);
    input.click();
    final file = await selected.future.timeout(const Duration(minutes: 2), onTimeout: () => null);
    if (file == null) return null;
    if (file.size <= 0 || file.size > PayrollDocument.maxBytes) {
      throw const FormatException('Choose a document of at most 25 MB');
    }
    final buffer = await file.arrayBuffer().toDart.timeout(const Duration(seconds: 20));
    final bytes = buffer.toDart.asUint8List();
    try {
      return PayrollDocument.fromBytes(file.type, bytes);
    } finally {
      bytes.fillRange(0, bytes.length, 0);
    }
  } finally {
    input.removeEventListener('change', change);
    input.removeEventListener('cancel', cancel);
    input.value = '';
    input.remove();
  }
}
