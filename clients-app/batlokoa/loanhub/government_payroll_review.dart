import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/foundation.dart' show mapEquals, listEquals;

import 'budget_preview.dart';
import 'payroll_document.dart';
import 'payroll_file_picker.dart';
import 'staff_gateway.dart';

/// The exact fields of LoanHub's payroll verification contract.
/// A national ID is taken from the registration/ID scan, not from CDAS.
class PayrollVerificationRequest {
  final Map<String, String> fields;
  final PayrollDocument identity, payslip;
  PayrollVerificationRequest(Map<String, String> registration, String employeeNo,
      this.identity, this.payslip)
      : fields = Map.unmodifiable({...registration, 'employee_no': employeeNo});
}

/// No default verifier and no verification URL. The normal company app
/// cannot construct an active workflow. A separately reviewed, authorized
/// adapter must supply the verification function. Tests inject synthetic I/O.
class PayrollReviewAccess {
  final Future<PayrollDocument?> Function(PayrollDocumentKind) pick;
  final Future<Map<String, dynamic>> Function(PayrollVerificationRequest) verify;
  const PayrollReviewAccess({this.pick = choosePayrollDocument, required this.verify});
}

bool validPayrollRegistration(Map<String, String> fields) {
  const keys = {'given_names', 'surname', 'date_of_birth', 'national_id', 'branch_id'};
  if (fields.length != keys.length || !keys.containsAll(fields.keys)) return false;
  final id = fields['national_id']!, dob = fields['date_of_birth']!;
  final parsed = DateTime.tryParse(dob);
  return RegExp(r'^[0-9]{12}$').hasMatch(id) && id != '000000000000' &&
      RegExp(r'^[0-9]{4}-[0-9]{2}-[0-9]{2}$').hasMatch(dob) &&
      parsed != null && parsed.toIso8601String().substring(0, 10) == dob &&
      parsed.year >= 1900 && parsed.isBefore(DateTime.now()) &&
      fields['given_names']!.trim().isNotEmpty &&
      fields['surname']!.trim().isNotEmpty && fields['branch_id']!.isNotEmpty;
}

/// Review-only: documents and the short-lived matched envelope never leave
/// this dialog except through the supplied verifier and read-only budget API.
/// Nothing is saved into a registration or used to create a borrower.
class GovernmentPayrollReview extends StatefulWidget {
  const GovernmentPayrollReview({super.key, required this.gateway,
    required this.access, required this.registration, required this.scopeCurrent,
    required this.instalments, required this.hasLoans, this.clock});
  final SameOriginStaffGateway gateway;
  final PayrollReviewAccess access;
  final Map<String, String> registration;
  final bool Function() scopeCurrent;
  final List<String> instalments;
  final bool hasLoans;
  final DateTime Function()? clock;

  @override
  State<GovernmentPayrollReview> createState() => _GovernmentPayrollReviewState();
}

class _GovernmentPayrollReviewState extends State<GovernmentPayrollReview> {
  final employee = TextEditingController();
  final documents = <PayrollDocumentKind, PayrollDocument>{};
  late final String? session;
  late final SameOriginStaffGateway originalGateway;
  late final PayrollReviewAccess originalAccess;
  late final Map<String, String> originalRegistration;
  late final List<String> originalInstalments;
  late final bool originalHasLoans;
  Timer? watcher;
  MatchedPayroll? matched;
  String? message;
  bool busy = false, lost = false;

  DateTime get now => widget.clock?.call() ?? DateTime.now();
  bool get current {
    if (!mounted || lost || session == null || session!.isEmpty) return false;
    try {
      return identical(widget.gateway, originalGateway) &&
          identical(widget.access, originalAccess) &&
          mapEquals(widget.registration, originalRegistration) &&
          listEquals(widget.instalments, originalInstalments) &&
          widget.hasLoans == originalHasLoans &&
          session == widget.gateway.csrfToken?.call() && widget.scopeCurrent();
    } catch (_) {
      return false;
    }
  }

  @override
  void initState() {
    super.initState();
    originalGateway = widget.gateway;
    originalAccess = widget.access;
    originalRegistration = Map.unmodifiable(widget.registration);
    originalInstalments = List.unmodifiable(widget.instalments);
    originalHasLoans = widget.hasLoans;
    try {
      session = originalGateway.csrfToken?.call();
    } catch (_) {
      session = null;
    }
    watcher = Timer.periodic(const Duration(seconds: 1), (_) {
      if (mounted && !current && !lost) invalidate();
    });
  }

  void clearDocuments() {
    for (final document in documents.values) {
      document.clear();
    }
    documents.clear();
  }

  void invalidate() {
    watcher?.cancel();
    clearDocuments();
    employee.clear();
    setState(() {
      lost = true;
      matched = null;
      message = null;
    });
  }

  Future<void> select(PayrollDocumentKind kind) async {
    if (busy || !current) return;
    setState(() { busy = true; message = null; matched = null; });
    PayrollDocument? selected;
    try {
      selected = await widget.access.pick(kind);
      if (!mounted) return;
      if (!current) { invalidate(); return; }
      if (selected == null) return;
      setState(() {
        documents.remove(kind)?.clear();
        documents[kind] = selected!;
      });
      selected = null;
    } catch (_) {
      if (mounted && current) setState(() => message = 'Document could not be selected. Choose a PDF, JPG or PNG under 25 MB.');
    } finally {
      selected?.clear();
      if (mounted) setState(() => busy = false);
    }
  }

  void remove(PayrollDocumentKind kind) {
    if (busy || !current) return;
    setState(() {
      documents.remove(kind)?.clear();
      matched = null;
      message = null;
    });
  }

  Future<void> verify() async {
    final number = employee.text.trim();
    if (busy || !current || !validPayrollRegistration(widget.registration) ||
        !RegExp(r'^[0-9]{1,100}$').hasMatch(number) || documents.length != 2) return;
    setState(() { busy = true; matched = null; message = null; });
    try {
      final request = PayrollVerificationRequest(originalRegistration, number,
          documents[PayrollDocumentKind.identity]!, documents[PayrollDocumentKind.payslip]!);
      final result = await widget.access.verify(request).timeout(const Duration(seconds: 60));
      if (!mounted) return;
      if (!current || employee.text.trim() != number) { invalidate(); return; }
      final payroll = MatchedPayroll.fromVerification(result);
      // LoanHub's verification receipt is valid for at most 900 seconds.
      if (!payroll.currentAt(now) ||
          payroll.expiresAt * 1000 > now.millisecondsSinceEpoch + 900000) {
        throw const FormatException('Expired or invalid payroll verification');
      }
      clearDocuments();
      employee.clear();
      setState(() => matched = payroll);
    } catch (_) {
      if (mounted && current) setState(() => message =
          'Payslip not verified or totals unavailable. Check the employee number, full names and date of birth on the original ID and payslip.');
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  void dispose() {
    watcher?.cancel();
    clearDocuments();
    employee.dispose();
    matched = null;
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final payroll = matched;
    if (current && payroll != null) {
      return BudgetPreview(gateway: widget.gateway, branch: widget.registration['branch_id']!,
        instalments: widget.instalments, hasLoans: widget.hasLoans,
        requiresMatchedPayroll: true, payroll: payroll,
        scopeCurrent: () => current, clock: widget.clock);
    }
    final allowed = current && validPayrollRegistration(widget.registration);
    return AlertDialog(
      title: const Text('Government payroll verification'),
      scrollable: true,
      content: !allowed
          ? const Text('Registration details or staff session changed. Close and review the current identity before trying again.')
          : Column(mainAxisSize: MainAxisSize.min, children: [
              const Text('Select one current government payslip and the checked national ID. Verification must match the employee number, full names and date of birth. No client registration is submitted.'),
              TextField(key: const Key('payroll-employee'), controller: employee,
                enabled: !busy, keyboardType: TextInputType.number,
                maxLength: 100, autocorrect: false, enableSuggestions: false,
                decoration: const InputDecoration(labelText: 'Employee number'),
                onChanged: (_) => setState(() => message = null)),
              for (final kind in PayrollDocumentKind.values)
                ListTile(
                  title: Text(kind == PayrollDocumentKind.identity ? 'National ID document' : 'Government payslip'),
                  subtitle: Text(documents.containsKey(kind) ? 'Selected' : 'Not selected'),
                  trailing: Row(mainAxisSize: MainAxisSize.min, children: [
                    TextButton(key: Key('payroll-pick-${kind.name}'),
                      onPressed: busy ? null : () => select(kind),
                      child: Text(documents.containsKey(kind) ? 'Replace' : 'Select')),
                    if (documents.containsKey(kind))
                      IconButton(key: Key('payroll-remove-${kind.name}'),
                        onPressed: busy ? null : () => remove(kind),
                        tooltip: 'Remove document', icon: const Icon(Icons.close)),
                  ]),
                ),
              if (message != null) Semantics(liveRegion: true, child: Text(message!)),
            ]),
      actions: [
        TextButton(onPressed: () => Navigator.pop(context), child: const Text('Close')),
        if (allowed) FilledButton(
          onPressed: busy || documents.length != 2 ||
              !RegExp(r'^[0-9]{1,100}$').hasMatch(employee.text.trim()) ? null : verify,
          child: Text(busy ? 'Checking…' : 'Verify payroll')),
      ],
    );
  }
}
