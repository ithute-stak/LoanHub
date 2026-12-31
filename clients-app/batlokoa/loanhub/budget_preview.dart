import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/foundation.dart' show listEquals, visibleForTesting;
import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;

import 'staff_gateway.dart';

int? _cents(String value) {
  final parts = value.trim().split('.');
  if (!RegExp(r'^[0-9]{1,12}([.][0-9]{1,2})?$').hasMatch(value.trim())) {
    return null;
  }
  return int.parse(parts.first) * 100 +
      (parts.length == 1 ? 0 : int.parse(parts.last.padRight(2, '0')));
}

String? trackedAmount(List<String> instalments) {
  var cents = 0;
  for (final amount in instalments) {
    final value = _cents(amount);
    if (value == null || value == 0) return null;
    cents += value;
  }
  if (cents >= 100000000000000) return null;
  return '${cents ~/ 100}.${(cents % 100).toString().padLeft(2, '0')}';
}

/// A matched payroll envelope from the verification response, never from
/// a manually entered amount. The server still authenticates the receipt/MAC.
/// This value is held only for the current registration dialog.
class MatchedPayroll {
  MatchedPayroll._(this.gross, this.net, this.deductions, this._receipt,
      this._signature, this.expiresAt, this.reviewScope);
  final String gross, net, deductions;
  final String _receipt, _signature;
  final int expiresAt;
  final String? reviewScope;

  factory MatchedPayroll.fromVerification(Map<String, dynamic> response) {
    const fields = {'gross', 'net', 'deductions', 'receipt', 'signature'};
    final value = response['income'];
    if (response['ok'] != true || value is! Map<String, dynamic> ||
        value.length != 5 ||
        !fields.containsAll(value.keys) ||
        response['expires_at'] is! int ||
        value.values.any((item) => item is! String)) {
      throw const FormatException('Payroll verification is incomplete');
    }
    final gross = value['gross'] as String;
    final net = value['net'] as String;
    final deductions = value['deductions'] as String;
    final receipt = value['receipt'] as String;
    final signature = value['signature'] as String;
    final expiry = response['expires_at'] as int;
    final scope = response['review_scope'];
    if (response.containsKey('review_scope') &&
        (scope is! String || !RegExp(r'^[a-f0-9]{64}$').hasMatch(scope))) {
      throw const FormatException('Invalid payroll review scope');
    }
    final g = _cents(gross), n = _cents(net), d = _cents(deductions);
    if (g == null || n == null || d == null || n == 0 || g != n + d ||
        !RegExp(r'^[0-9]{10}[.][a-f0-9]{64}$').hasMatch(receipt) ||
        !RegExp(r'^[a-f0-9]{64}$').hasMatch(signature) ||
        response['proof'] != receipt ||
        int.parse(receipt.split('.').first) != expiry) {
      throw const FormatException('Payroll verification is incomplete');
    }
    return MatchedPayroll._(gross, net, deductions, receipt, signature, expiry, scope as String?);
  }

  bool currentAt(DateTime time) =>
      expiresAt * 1000 > time.millisecondsSinceEpoch;

  Map<String, String> toRequest() => {
    'gross': gross, 'net': net, 'deductions': deductions,
    'receipt': _receipt, 'signature': _signature,
  };
}

/// Fail before consuming a known-invalid response. For chunked responses,
/// cap every chunk as it arrives, without awaiting a stream-cancellation
/// future before surfacing a rejected estimate.
@visibleForTesting
Future<String> readBoundedBudgetResponse(http.StreamedResponse response) async {
  const limit = 4096;
  if (response.statusCode != 200 ||
      response.headers['content-type']?.split(';').first != 'application/json' ||
      (response.contentLength != null && response.contentLength! > limit)) {
    unawaited(response.stream.listen((_) {}).cancel().catchError((Object _) {}));
    throw const FormatException();
  }
  final bytes = await response.stream.fold<BytesBuilder>(
    BytesBuilder(copy: false), (buffer, chunk) {
      if (buffer.length + chunk.length > limit) throw const FormatException();
      return buffer..add(chunk);
    });
  return utf8.decode(bytes.takeBytes());
}

/// This dialog never modifies the registration form or submits a client.
class BudgetPreview extends StatefulWidget {
  const BudgetPreview({super.key, required this.gateway, required this.branch,
      required this.instalments, required this.hasLoans,
      this.payroll, this.requiresMatchedPayroll = false, this.clock, this.scopeCurrent});

  final SameOriginStaffGateway gateway;
  final String branch;
  final List<String> instalments;
  final bool hasLoans;
  final MatchedPayroll? payroll;
  final bool requiresMatchedPayroll;
  final DateTime Function()? clock;
  final bool Function()? scopeCurrent;

  @override
  State<BudgetPreview> createState() => _BudgetPreviewState();
}

class _BudgetPreviewState extends State<BudgetPreview> {
  static const labels = {
    'net': 'Monthly take-home pay (M)',
    'living': 'Monthly living expenses (M)',
    'dependants': 'Number of dependants',
    'loanhub': 'Monthly LoanHub payments (M)',
    'debt': 'Other payments outside the tracker (M)',
    'payroll_debt': 'Loan payments already taken from pay (M)',
  };
  GlobalKey<FormState> form = GlobalKey<FormState>();
  final values = <String, String>{};
  bool busy = false;
  String? message;
  String? _sessionProof;
  bool _scopeInvalidated = false;
  Timer? _expiryTimer;

  DateTime get _now => widget.clock?.call() ?? DateTime.now();
  bool get _scopeAvailable {
    if (_scopeInvalidated) return false;
    try {
      final proof = _sessionProof;
      return proof != null && proof.isNotEmpty &&
          proof == widget.gateway.csrfToken?.call() &&
          (widget.scopeCurrent?.call() ?? true);
    } catch (_) {
      return false;
    }
  }
  bool get _payrollAvailable => _scopeAvailable &&
      (widget.payroll?.currentAt(_now) ?? !widget.requiresMatchedPayroll);

  void _watchExpiry() {
    _expiryTimer?.cancel();
    if (!_payrollAvailable) {
      _clearUnavailable();
      return;
    }
    // Manual and verified estimates both belong to the opening session.
    // Never keep the amounts visible after its proof changes, even while idle.
    _expiryTimer = Timer.periodic(const Duration(seconds: 1), (timer) {
      if (!_payrollAvailable) {
        timer.cancel();
        if (mounted) setState(_clearUnavailable);
      }
    });
  }

  void _clearUnavailable() {
    if (!_scopeAvailable) _scopeInvalidated = true;
    message = null;
    values.clear();
    form = GlobalKey<FormState>();
  }

  @override
  void initState() {
    super.initState();
    try {
      _sessionProof = widget.gateway.csrfToken?.call();
    } catch (_) {
      _scopeInvalidated = true;
    }
    _watchExpiry();
  }

  @override
  void didUpdateWidget(covariant BudgetPreview oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!identical(oldWidget.payroll, widget.payroll) ||
        oldWidget.branch != widget.branch ||
        oldWidget.gateway != widget.gateway ||
        oldWidget.hasLoans != widget.hasLoans ||
        !listEquals(oldWidget.instalments, widget.instalments) ||
        oldWidget.requiresMatchedPayroll != widget.requiresMatchedPayroll) {
      if (!identical(oldWidget.gateway, widget.gateway)) _scopeInvalidated = true;
      message = null;
      values.clear();
      form = GlobalKey<FormState>();
      _watchExpiry();
    }
  }

  @override
  void dispose() {
    _expiryTimer?.cancel();
    super.dispose();
  }

  Future<void> calculate(String tracked) async {
    if (busy) return;
    if (!_payrollAvailable) {
      setState(_clearUnavailable);
      return;
    }
    if (form.currentState?.validate() != true) return;
    final payroll = widget.payroll;
    final branch = widget.branch;
    final hasLoans = widget.hasLoans;
    final instalments = List<String>.of(widget.instalments);
    final total = _cents(tracked)! + _cents(values['loanhub']!)! +
        _cents(values['debt']!)!;
    if (_cents(values['payroll_debt']!)! > total || (widget.hasLoans && total == 0) ||
        (payroll != null &&
            _cents(values['payroll_debt']!)! > _cents(payroll.deductions)!)) {
      setState(() => message = 'Check monthly payments and the amount already deducted.');
      return;
    }
    setState(() { busy = true; message = null; });
    try {
      final gateway = widget.gateway;
      final csrf = _sessionProof;
      if (csrf == null || csrf.isEmpty || csrf != gateway.csrfToken?.call()) {
        throw StateError('Staff session changed');
      }
      // The signed payroll envelope must not follow an HTTP redirect to
      // another path or origin. Bound the response while consuming the stream,
      // just as the payroll verification request does.
      final request = http.Request('POST',
          gateway.origin.resolve('/api/v1/staff/clients/registration-budget'))
        ..followRedirects = false
        ..headers.addAll({
          'Content-Type': 'application/json',
          'Accept': 'application/json',
          'X-CSRF-Token': csrf,
          'Cache-Control': 'no-store',
        })
        ..body = jsonEncode({
          for (final entry in values.entries)
            if (payroll == null || entry.key != 'net') entry.key: entry.value,
          if (payroll != null) 'payroll': payroll.toRequest(),
          if (payroll?.reviewScope != null) 'review_scope': payroll!.reviewScope,
          'branch_id': branch,
          'dependants': int.parse(values['dependants']!),
          'tracked': tracked,
        });
      final body = await gateway.client.send(request).then(readBoundedBudgetResponse)
          .timeout(const Duration(seconds: 25));
      if (!mounted) return;
      if (csrf != gateway.csrfToken?.call() ||
          !identical(widget.gateway, gateway) || branch != widget.branch ||
          !identical(widget.payroll, payroll) || !_payrollAvailable ||
          hasLoans != widget.hasLoans || !listEquals(instalments, widget.instalments)) {
        throw StateError('Staff session or payroll changed');
      }
      final data = jsonDecode(body);
      if (data is! Map<String, dynamic> || data['source'] != (payroll == null ? 'manual' : 'matched_payslip') ||
          data['estimate'] is! String || _cents(data['estimate'] as String) == null) {
        throw const FormatException();
      }
      if (mounted) setState(() => message =
          'Estimated monthly instalment limit M${data["estimate"]}. This is not loan approval.');
    } catch (_) {
      if (mounted) setState(() {
        if (!_payrollAvailable) {
          _clearUnavailable();
        } else {
          message = 'Estimate unavailable. Check your session and amounts.';
        }
      });
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    // Registration rejects retained debt rows after the loan declaration is
    // cleared. Do not let the affordability preview silently omit them.
    final debtConflict = !widget.hasLoans && widget.instalments.isNotEmpty;
    final tracked = debtConflict ? null : trackedAmount(widget.instalments);
    final payroll = widget.payroll;
    return AlertDialog(
      title: const Text('Monthly affordability'),
      scrollable: true,
      content: !_scopeAvailable
          ? const Text('Registration or staff session changed. Close and verify the current borrower again.')
          : !_payrollAvailable
          ? const Text('Verify the current ID and government payslip with CDAS before estimating. A missing or expired payroll proof cannot be replaced with manual income.')
          : tracked == null
          ? Text(debtConflict
              ? 'Re-enable existing loans or remove the retained debt entries before estimating.'
              : 'Complete the monthly instalment for each external loan first.')
          : Form(key: form, child: Column(mainAxisSize: MainAxisSize.min, children: [
              Text('External instalments of M$tracked are included. Enter zero where none apply.'),
              if (payroll != null)
                Text('Verified take-home pay M${payroll.net} • deductions M${payroll.deductions}'),
              for (final entry in labels.entries.where((entry) =>
                  payroll == null || entry.key != 'net'))
                TextFormField(
                  enabled: !busy,
                  decoration: InputDecoration(labelText: entry.value),
                  keyboardType: TextInputType.numberWithOptions(decimal: entry.key != 'dependants'),
                  onChanged: (value) => setState(() { values[entry.key] = value.trim(); message = null; }),
                  validator: (text) {
                    final value = (text ?? '').trim();
                    if (entry.key == 'dependants') {
                      return RegExp(r'^[0-9]{1,3}$').hasMatch(value) ? null : 'Enter 0 to 999';
                    }
                    final cents = _cents(value);
                    if (cents == null) return 'Enter a non-negative amount with up to two decimals';
                    return entry.key == 'net' && cents == 0 ? 'Enter positive take-home pay' : null;
                  },
                ),
              if (message != null) Semantics(liveRegion: true, child: Text(message!)),
            ])),
      actions: [
        TextButton(onPressed: () => Navigator.pop(context), child: const Text('Close')),
        if (_payrollAvailable && tracked != null) FilledButton(
          onPressed: busy ? null : () => calculate(tracked),
          child: Text(busy ? 'Checking…' : 'Estimate'),
        ),
      ],
    );
  }
}
