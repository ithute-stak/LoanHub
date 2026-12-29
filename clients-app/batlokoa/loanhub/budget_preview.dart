import 'dart:convert';

import 'package:flutter/material.dart';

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

/// This dialog never modifies the registration form or submits a client.
class BudgetPreview extends StatefulWidget {
  const BudgetPreview({super.key, required this.gateway, required this.branch,
      required this.instalments, required this.hasLoans});

  final SameOriginStaffGateway gateway;
  final String branch;
  final List<String> instalments;
  final bool hasLoans;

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
  final form = GlobalKey<FormState>();
  final values = <String, String>{};
  bool busy = false;
  String? message;
  String? _sessionProof;

  @override
  void initState() {
    super.initState();
    _sessionProof = widget.gateway.csrfToken?.call();
  }

  Future<void> calculate(String tracked) async {
    if (busy || form.currentState?.validate() != true) return;
    final total = _cents(tracked)! + _cents(values['loanhub']!)! +
        _cents(values['debt']!)!;
    if (_cents(values['payroll_debt']!)! > total || (widget.hasLoans && total == 0)) {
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
      final response = await gateway.client.post(
        gateway.origin.resolve('/api/v1/staff/clients/registration-budget'),
        headers: {
          'Content-Type': 'application/json',
          'Accept': 'application/json',
          'X-CSRF-Token': csrf,
          'Cache-Control': 'no-store',
        },
        body: jsonEncode({
          ...values,
          'branch_id': widget.branch,
          'dependants': int.parse(values['dependants']!),
          'tracked': tracked,
        }),
      ).timeout(const Duration(seconds: 25));
      if (!mounted) return;
      if (csrf != gateway.csrfToken?.call()) throw StateError('Staff session changed');
      if (response.statusCode != 200 || response.bodyBytes.length > 4096 ||
          response.headers['content-type']?.split(';').first != 'application/json') {
        throw const FormatException();
      }
      final data = jsonDecode(response.body);
      if (data is! Map<String, dynamic> || data['source'] != 'manual' ||
          data['estimate'] is! String || _cents(data['estimate'] as String) == null) {
        throw const FormatException();
      }
      if (mounted) setState(() => message =
          'Estimated monthly instalment limit M${data["estimate"]}. This is not loan approval.');
    } catch (_) {
      if (mounted) setState(() => message = 'Estimate unavailable. Check your session and amounts.');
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
    return AlertDialog(
      title: const Text('Monthly affordability'),
      scrollable: true,
      content: tracked == null
          ? Text(debtConflict
              ? 'Re-enable existing loans or remove the retained debt entries before estimating.'
              : 'Complete the monthly instalment for each external loan first.')
          : Form(key: form, child: Column(mainAxisSize: MainAxisSize.min, children: [
              Text('External instalments of M$tracked are included. Enter zero where none apply.'),
              for (final entry in labels.entries)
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
        if (tracked != null) FilledButton(
          onPressed: busy ? null : () => calculate(tracked),
          child: Text(busy ? 'Checking…' : 'Estimate'),
        ),
      ],
    );
  }
}
