import 'dart:typed_data';

enum PayrollDocumentKind { identity, payslip }

/// A bounded in-memory copy. The server still validates and scans the content.
/// No filename from the user's device, preview URL or browser storage is used.
class PayrollDocument {
  static const maxBytes = 25 * 1024 * 1024;
  final String mime;
  final String filename;
  final Uint8List _bytes;
  bool _cleared = false;

  PayrollDocument._(this.mime, this.filename, this._bytes);

  factory PayrollDocument.fromBytes(String mime, Uint8List bytes) {
    if (bytes.isEmpty || bytes.length > maxBytes) {
      throw const FormatException('Choose a document of at most 25 MB');
    }
    bool starts(List<int> magic) => bytes.length >= magic.length &&
        List.generate(magic.length, (i) => bytes[i] == magic[i]).every((v) => v);
    final extension = switch (mime) {
      'application/pdf' when starts([37, 80, 68, 70, 45]) => 'pdf',
      'image/jpeg' when starts([255, 216, 255]) => 'jpg',
      'image/png' when starts([137, 80, 78, 71, 13, 10, 26, 10]) => 'png',
      _ => throw const FormatException('Choose a PDF, JPG or PNG document'),
    };
    return PayrollDocument._(mime, 'document.$extension', Uint8List.fromList(bytes));
  }

  Uint8List copyBytes() {
    if (_cleared) throw StateError('Document selection was cleared');
    return Uint8List.fromList(_bytes);
  }

  void clear() {
    _bytes.fillRange(0, _bytes.length, 0);
    _cleared = true;
  }
}
