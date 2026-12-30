// Test-only third bundle. All document bytes, identity and branch are synthetic.
import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:batlokoa/budget_preview.dart';
import 'package:batlokoa/government_payroll_review.dart';
import 'package:batlokoa/payroll_document.dart';
import 'package:batlokoa/staff_gateway.dart';
import 'package:batlokoa/staff_gateway_factory.dart';
import 'package:flutter/material.dart';

const branch = '00000000-0000-4000-8000-000000000001';
const identity = {
  'branch_id': branch, 'given_names': 'Sýnthetic Middle', 'surname': 'Borrower',
  'date_of_birth': '1992-02-29', 'national_id': '111111111111',
};

void main() => runApp(const MaterialApp(home: PayrollBrowserReview()));

class PayrollBrowserReview extends StatefulWidget {
  const PayrollBrowserReview({super.key});
  @override
  State<PayrollBrowserReview> createState() => _PayrollBrowserReviewState();
}

class _PayrollBrowserReviewState extends State<PayrollBrowserReview> {
  final staffGateway = createStaffGateway();
  String status = 'Checking synthetic payroll review';
  bool verified = false;

  @override
  void initState() {
    super.initState();
    unawaited(review());
  }

  Future<void> review() async {
    PayrollDocument? id, payslip;
    try {
      final gateway = staffGateway as SameOriginStaffGateway;
      final access = await PayrollReviewAccess.discoverSynthetic(gateway, branch);
      if (access == null) {
        if (mounted) setState(() => status = 'Synthetic payroll review unavailable');
        return;
      }
      id = PayrollDocument.fromBytes('application/pdf', Uint8List.fromList(
          utf8.encode('%PDF-1.4\nSYNTHETIC BROWSER ID\n%%EOF')));
      payslip = PayrollDocument.fromBytes('application/pdf', Uint8List.fromList(
          utf8.encode('%PDF-1.4\nSYNTHETIC BROWSER PAY\n%%EOF')));
      final data = await access.verify(PayrollVerificationRequest(identity, '0000421', id, payslip));
      final payroll = MatchedPayroll.fromVerification(data);
      if (payroll.reviewScope == null || payroll.net != '2999.90') {
        throw const FormatException('Unexpected synthetic proof');
      }
      final proof = gateway.csrfToken?.call();
      if (proof == null) throw StateError('Session unavailable');
      // Exercise the exact budget envelope that the real BudgetPreview widget
      // sends. The widget's UI and transition are independently widget-tested.
      final estimate = await gateway.client.post(
        gateway.origin.resolve('/api/v1/staff/clients/registration-budget'),
        headers: {'Content-Type': 'application/json', 'Accept': 'application/json',
          'X-CSRF-Token': proof, 'Cache-Control': 'no-store'},
        body: jsonEncode({'branch_id': branch, 'payroll': payroll.toRequest(),
          'review_scope': payroll.reviewScope, 'tracked': '600.00', 'loanhub': '300.00',
          'debt': '100.00', 'payroll_debt': '400.00', 'living': '500.00', 'dependants': 2}),
      ).timeout(const Duration(seconds: 20));
      final result = jsonDecode(estimate.body);
      if (estimate.statusCode != 200 || result['source'] != 'matched_payslip' ||
          result['estimate'] != '499.95' || proof != gateway.csrfToken?.call()) {
        throw const FormatException('Unexpected synthetic estimate');
      }
      if (mounted) setState(() {
        verified = true;
        status = 'Verified synthetic payroll M2999.90 and estimate M499.95';
      });
    } catch (_) {
      if (mounted) setState(() => status = 'Synthetic payroll review failed');
    } finally {
      id?.clear();
      payslip?.clear();
    }
  }

  Future<void> signOut() async {
    try {
      await staffGateway.logout();
      if (mounted) setState(() { status = 'Synthetic staff signed out'; verified = false; });
    } catch (_) {
      if (mounted) setState(() { status = 'Synthetic payroll review failed'; verified = false; });
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(body: Center(
    child: Column(mainAxisSize: MainAxisSize.min, children: [
      Text(status),
      if (verified) FilledButton(onPressed: signOut, child: const Text('Sign out synthetic staff')),
    ]),
  ));
}
