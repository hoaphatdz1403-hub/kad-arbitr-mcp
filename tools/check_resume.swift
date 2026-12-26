// Offline test. Run the following commands from the repository root on macOS.
// tmp=$(mktemp -d)
// echo 'let scriptChronology="", scriptBatch=""' > "$tmp/Embedded.swift"
// swiftc -parse-as-library -enable-testing -emit-module -emit-library -module-name KadBatch KadBatch.swift "$tmp/Embedded.swift" -o "$tmp/libKadBatch.dylib"
// swiftc -parse-as-library -I "$tmp" -L "$tmp" -lKadBatch tools/check_resume.swift -o "$tmp/check" && "$tmp/check"
import Foundation
@testable import KadBatch

@main struct CheckResume {
  // Feed fresh JSON through the worker's actual stdin reader. All fixtures
  // are tiny, so writing them before draining the pipe cannot block.
  static func readPlan(_ json: String) throws -> ResumePlan {
    let saved = dup(STDIN_FILENO)
    let input = Pipe()
    precondition(saved >= 0 && dup2(input.fileHandleForReading.fileDescriptor, STDIN_FILENO) >= 0)
    defer {
      dup2(saved, STDIN_FILENO)
      close(saved)
    }
    try input.fileHandleForWriting.write(contentsOf: Data(json.utf8))
    try input.fileHandleForWriting.close()
    return try ResumePlan.read()
  }

  @MainActor static func main() throws {
    let card = "11111111-1111-4111-8111-111111111111"
    let first = "22222222-2222-4222-8222-222222222222"
    let last = "33333333-3333-4333-8333-333333333333"
    let base = "https://kad.arbitr.ru"
    let one = "\(base)/Kad/PdfDocument/\(card)/\(first)/A77-1.pdf"
    let two = "\(base)/Document/Pdf/\(card)/\(last)/A77-2.pdf?isAddStamp=True"
    let payload = """
      {"card":"\(base)/Card/\(card)","documents":[{"index":4,"url":"\(one)"},{"index":53,"url":"\(two)"}]}
      """
    let browser = CaseBrowser()
    let plan = try readPlan(payload)
    let target = URL(string: plan.card)!
    let result = try browser.validate(plan.documents, card: target)
    precondition(result.map { $0.0 } == [4, 53])
    precondition(result.map { $0.1.absoluteString } == [one, two])

    for invalid in ["{}", "[]", "{", payload.replacingOccurrences(of: "/Card/", with: "/Other/"),
                    payload.replacingOccurrences(of: "kad.arbitr.ru", with: "invalid.example")] {
      do {
        _ = try readPlan(invalid)
        fatalError("invalid plan accepted")
      } catch BrowserError.code("invalid_resume") {}
    }
    for (index, url) in [
      (0, two), (-1, two), (4, two), (9, one),
      (9, two.replacingOccurrences(of: last, with: first)),
      (9, two.replacingOccurrences(of: card, with: last)),
      (9, two.replacingOccurrences(of: last, with: "not-a-uuid")),
      (9, two.replacingOccurrences(of: "kad.arbitr.ru", with: "kad.arbitr.ru.invalid.example")),
      (9, two + "&extra=1"), (9, two + "#fragment"),
      (9, one.replacingOccurrences(of: "A77-1", with: "A77%2f1")),
    ] {
      do {
        _ = try browser.validate([plan.documents[0], .init(index: index, url: url)], card: target)
        fatalError("invalid document accepted")
      } catch BrowserError.code("invalid_document") {}
    }
    print(#"{"ok":true,"offline":true,"sparse_indices":[4,53],"invalid_inputs":16}"#)
  }
}
