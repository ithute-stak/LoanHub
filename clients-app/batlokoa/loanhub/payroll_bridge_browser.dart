// Test-only third bundle. All identity and branch fields are synthetic.
// Drive the real payroll dialog, native web picker and budget widget rather
// than posting an imitation of their request from a test-only Dart client.
import 'dart:async';

import 'package:batlokoa/government_payroll_review.dart';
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
  PayrollReviewAccess? access;

  @override
  void initState() {
    super.initState();
    unawaited(review());
  }

  Future<void> review() async {
    try {
      final gateway = staffGateway as SameOriginStaffGateway;
      final discovered = await PayrollReviewAccess.discoverSynthetic(gateway, branch);
      if (mounted) setState(() {
        access = discovered;
        status = discovered == null
            ? 'Synthetic payroll review unavailable' : 'Synthetic payroll review ready';
      });
    } catch (_) {
      if (mounted) setState(() => status = 'Synthetic payroll review failed');
    }
  }

  Future<void> openReview() async {
    final gateway = staffGateway as SameOriginStaffGateway;
    final currentAccess = access;
    final proof = gateway.csrfToken?.call();
    if (currentAccess == null || proof == null) return;
    await showDialog<void>(context: context, barrierDismissible: false,
      builder: (_) => GovernmentPayrollReview(gateway: gateway, access: currentAccess,
        registration: identity, instalments: const ['600.00'], hasLoans: true,
        scopeCurrent: () => mounted && identical(access, currentAccess) &&
            gateway.csrfToken?.call() == proof));
  }

  Future<void> signOut() async {
    try {
      await staffGateway.logout();
      if (mounted) setState(() { status = 'Synthetic staff signed out'; access = null; });
    } catch (_) {
      if (mounted) setState(() { status = 'Synthetic payroll review failed'; access = null; });
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(body: Center(
    child: Column(mainAxisSize: MainAxisSize.min, children: [
      Text(status),
      if (access != null) ...[
        FilledButton(onPressed: openReview, child: const Text('Open synthetic government review')),
        TextButton(onPressed: signOut, child: const Text('Sign out synthetic staff')),
      ],
    ]),
  ));
}
