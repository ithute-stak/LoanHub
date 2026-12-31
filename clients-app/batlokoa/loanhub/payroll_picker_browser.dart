// Test-only entry point compiled separately by the branch review.
// No LoanHub/verification requests, real files, or credentials.
import 'dart:async';
import 'dart:js_interop';

import 'package:web/web.dart' as web;
import 'package:batlokoa/payroll_document.dart';
import 'package:batlokoa/payroll_file_picker.dart';

void main() {
  final choose = web.HTMLButtonElement()..textContent = 'Choose fixture document';
  final clear = web.HTMLButtonElement()..textContent = 'Clear fixture document';
  final status = web.HTMLDivElement()..id = 'picker-status'..textContent = 'ready';
  PayrollDocument? retained;
  Future<void> select() async {
    status.textContent = 'selecting';
    choose.disabled = true;
    try {
      final doc = await choosePayrollDocument(PayrollDocumentKind.identity);
      if (doc == null) {
        status.textContent = 'cancelled';
        return;
      }
      retained?.clear();
      retained = doc;
      status.textContent = 'selected ${doc.mime}';
    } catch (_) {
      status.textContent = 'rejected';
    } finally {
      choose.disabled = false;
    }
  }
  choose.addEventListener('click', ((web.Event _) {
    unawaited(select());
  }).toJS);
  clear.addEventListener('click', ((web.Event _) {
    final doc = retained;
    retained = null;
    doc?.clear();
    var discarded = false;
    try {
      doc?.copyBytes();
    } on StateError {
      discarded = true;
    }
    status.textContent = discarded ? 'cleared' : 'no selection';
  }).toJS);
  final body = web.document.body!;
  body.appendChild(choose);
  body.appendChild(clear);
  body.appendChild(status);
}
