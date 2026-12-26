// A second PDF engine for regression testing. No requests, no local archive selection by the site.
import Foundation
import PDFKit

struct Manifest: Decodable {
  let complete: Bool
  let run_id: String
  let documents: [Entry]
  struct Entry: Decodable {
    let index: Int
    let pages: Int
  }
}
struct CheckError: Error { let message: String }
func check() throws {
  guard CommandLine.arguments.count == 2 else {
    throw CheckError(message: "usage: check_pdfkit RUN_FOLDER")
  }
  let folder = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
  let m = try JSONDecoder().decode(
    Manifest.self, from: Data(contentsOf: folder.appendingPathComponent("manifest.json")))
  guard m.complete, !m.documents.isEmpty, folder.lastPathComponent == m.run_id else {
    throw CheckError(message: "incomplete")
  }
  var total = 0
  var empty = [[Int]]()
  var short = [Int]()
  for (i, entry) in m.documents.enumerated() {
    let file = folder.appendingPathComponent(String(format: "PDF/%04d.pdf", i + 1))
    guard entry.index == i + 1, entry.pages > 0,
      let doc = PDFDocument(data: try Data(contentsOf: file)),
      !doc.isLocked, doc.pageCount == entry.pages
    else { throw CheckError(message: "page_count") }
    for page in 0..<doc.pageCount {
      guard let p = doc.page(at: page) else { throw CheckError(message: "no_page") }
      let n = (p.string ?? "").filter { !$0.isWhitespace }.count
      if n == 0 { empty.append([i + 1, page + 1]) }
      if doc.pageCount == 1 && n < 250 { short.append(i + 1) }
      total += 1
    }
  }
  let summary: [String: Any] = [
    "ok": empty.isEmpty, "engine": "PDFKit", "run_id": m.run_id,
    "documents": m.documents.count, "pages": total, "empty": empty, "short": short,
  ]
  FileHandle.standardOutput.write(
    try JSONSerialization.data(withJSONObject: summary, options: [.sortedKeys]) + Data([10]))
  if !empty.isEmpty { exit(1) }
}
do { try check() } catch {
  fputs("PDFKit could not verify this run.\n", stderr)
  exit(1)
}
