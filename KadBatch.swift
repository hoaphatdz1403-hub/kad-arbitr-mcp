import AppKit
import CryptoKit
import WebKit

private let home = "https://kad.arbitr.ru/"
private let cardPath = #"^/Card/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/?$"#
func matches(_ input: String, _ pattern: String) -> Bool {
  input.range(of: pattern, options: [.regularExpression, .caseInsensitive]) != nil
}
func report(_ state: [String: Any]) {
  if let data = try? JSONSerialization.data(
    withJSONObject: state, options: [.sortedKeys, .withoutEscapingSlashes])
  {
    FileHandle.standardOutput.write(data + Data([10]))
  }
}
enum BrowserError: Error { case code(String) }

// A continuation is provided only by the running Python worker. The WebKit
// process has no archive path, run ID or access to any old download.
struct ResumePlan: Decodable {
  struct Document: Decodable {
    let index: Int
    let url: String
  }
  let card: String
  let documents: [Document]

  static func read() throws -> ResumePlan {
    let limit = 36 * 1024 * 1024
    var data = Data()
    while let part = try FileHandle.standardInput.read(upToCount: 65536), !part.isEmpty {
      guard part.count <= limit - data.count else { throw BrowserError.code("invalid_resume") }
      data.append(part)
    }
    guard let plan = try? JSONDecoder().decode(Self.self, from: data),
      !plan.documents.isEmpty, let url = URL(string: plan.card),
      plan.card == home + String(url.path.dropFirst()), matches(url.path, cardPath)
    else { throw BrowserError.code("invalid_resume") }
    return plan
  }
}

@MainActor
final class CaseBrowser: NSObject, WKNavigationDelegate, WKDownloadDelegate {
  private var web: WKWebView!
  private var frame: NSWindow!
  private var currentURL = URL(string: home)!
  private var failure: String?
  private var phase = "init"
  private var sessionDir: URL?
  private var key: String = ""
  private var pager: [String: Any]?

  private var didLoad = false
  func webView(
    _ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
    decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
  ) {
    if terminalHTML {
      decisionHandler(.cancel)
      return
    }
    guard action.targetFrame?.isMainFrame == true, let target = action.request.url,
      selected == nil ? target == currentURL : isSelected(target),
      !action.shouldPerformDownload
    else {
      decisionHandler(.cancel)
      return
    }
    if action.request.httpMethod == "GET" {
      decisionHandler(.allow)
      return
    }
    // KAD's public download page submits its own form to the very same
    // document. Only WebKit may submit it, once, from that exact page.
    // The connector never inspects, generates or replays any form data.
    guard action.request.httpMethod == "POST", !sentDocumentForm, isSelected(target),
      target == intermediate, target.path.lowercased().hasPrefix("/document/pdf/"),
      action.sourceFrame.isMainFrame, action.sourceFrame.request.url == target,
      webView.url == target
    else {
      failure = "origin_mismatch"
      decisionHandler(.cancel)
      return
    }
    sentDocumentForm = true
    decisionHandler(.allow)
  }
  func webView(
    _ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
    decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void
  ) {
    if selected != nil {
      guard response.isForMainFrame, isSelected(response.response.url),
        let http = response.response as? HTTPURLResponse
      else {
        failure = "origin_mismatch"
        decisionHandler(.cancel)
        return
      }
      switch http.statusCode {
      case 200:
        if http.mimeType == "text/html" {
          htmlCount += 1
          // Inspect an unexpected final page for an access challenge before
          // failing. Do not permit navigation or another form submission.
          terminalHTML = htmlCount > 2 || sentDocumentForm
          intermediate = terminalHTML ? nil : http.url
          didLoad = false
          decisionHandler(.allow)
          return
        } else if http.expectedContentLength > maxSize {
          failure = "document_too_large"
        } else if ["application/pdf", "application/octet-stream"].contains(http.mimeType ?? "") {
          actual = http.url
          expectedSize = http.expectedContentLength
          decisionHandler(.download)
          return
        } else {
          failure = "invalid_pdf"
        }
      case 401, 403:
        failure = "verification_required"
      case 404, 410: failure = "document_unavailable"
      case 429: failure = "limited"
      default: failure = "site_unavailable"
      }
      decisionHandler(.cancel)
      return
    }
    guard response.isForMainFrame, response.response.url == currentURL,
      let http = response.response as? HTTPURLResponse
    else {
      decisionHandler(.cancel)
      return
    }
    if http.statusCode != 200 || http.mimeType != "text/html" {
      failure = "http_\(http.statusCode)"
      decisionHandler(.cancel)
      return
    }
    decisionHandler(.allow)
  }
  func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) { didLoad = true }
  private func navigationFailed(_ error: Error, kind: String) {
    // A policy cancellation following a challenge must retain the HTTP error.
    guard failure == nil, actual == nil else { return }
    let cause = error as NSError
    if selected != nil, htmlCount == 0, cause.domain == NSURLErrorDomain,
      [NSURLErrorTimedOut, NSURLErrorNetworkConnectionLost, NSURLErrorCannotConnectToHost]
        .contains(cause.code)
    {
      failure = "network_error"
    } else {
      failure = "\(kind)_\(cause.code)"
    }
  }
  func webView(
    _ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
    withError error: Error
  ) {
    navigationFailed(error, kind: "connection")
  }
  func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
    navigationFailed(error, kind: "navigation")
  }
  func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
    failure = "renderer_terminated"
  }

  // A fresh nonpersistent data store. Block third-party resources and all
  // paths except public application assets, search and the case chronology.
  func configure() async throws {
    let base = URL(fileURLWithPath: FileManager.default.currentDirectoryPath, isDirectory: true)
    let temp = base.appendingPathComponent(".kad-" + UUID().uuidString, isDirectory: true)
    try FileManager.default.createDirectory(
      at: temp, withIntermediateDirectories: false,
      attributes: [.posixPermissions: 0o700])
    sessionDir = temp
    let store = WKContentRuleListStore(url: temp)!
    func rule(_ match: String, _ action: String) -> [String: Any] {
      return ["trigger": ["url-filter": match], "action": ["type": action]]
    }
    var rules = [rule(".*", "block")]
    var routes = ["$", "favicon[.]ico$", "kad/searchinstances$", "card/[a-f0-9-]+/?$"]
    routes += ["content", "static", "wasm", "images", "fonts", "bundles"].map { $0 + "/" }
    let jsonRoutes = [
      "kad": [
        "instance", "instances", "instancedocumentspage", "instancedocuments", "casedocuments",
        "caseparticipants",
        "documents", "judges", "casejudges", "caseacts", "caseinfo", "chronology", "courts",
      ],
      "card": [
        "participants", "documents", "judges", "acts", "instance", "instances", "caseinfo",
        "chronology",
      ],
      "instance": ["document", "documents", "items"],
    ]
    for (prefix, names) in jsonRoutes {
      for name in names {
        routes.append(prefix + "/" + name + "/?$")
        routes.append(prefix + "/" + name + "/?[?]")
      }
    }
    for path in routes {
      rules.append(rule("^https://kad[.]arbitr[.]ru/" + path, "ignore-previous-rules"))
    }
    // Only navigations matching the selected document will be accepted by the delegate.
    for prefix in ["kad/pdfdocument", "document/pdf"] {
      rules.append([
        "trigger": [
          "url-filter": "^https://kad[.]arbitr[.]ru/" + prefix
            + "/[a-f0-9-]+/[a-f0-9-]+/[^/?]+[.]pdf", "resource-type": ["document"],
        ],
        "action": ["type": "ignore-previous-rules"],
      ])
    }
    let encoded = String(decoding: try JSONSerialization.data(withJSONObject: rules), as: UTF8.self)
    let compiled: WKContentRuleList = try await withCheckedThrowingContinuation { continuation in
      store.compileContentRuleList(forIdentifier: "public-kad", encodedContentRuleList: encoded) {
        list, _ in
        if let list {
          continuation.resume(returning: list)
        } else {
          continuation.resume(throwing: BrowserError.code("rules_rejected"))
        }
      }
    }
    let config = WKWebViewConfiguration()
    config.websiteDataStore = WKWebsiteDataStore.nonPersistent()
    config.preferences.javaScriptCanOpenWindowsAutomatically = false
    config.userContentController.add(compiled)
    let rect = NSRect(x: 0, y: 0, width: 1440, height: 980)
    web = WKWebView(frame: rect, configuration: config)
    web.navigationDelegate = self
    frame = NSWindow(contentRect: rect, styleMask: .borderless, backing: .buffered, defer: true)
    frame.contentView = web
  }
  func stop() {
    web?.stopLoading()
    frame?.contentView = nil
    web = nil
    if let sessionDir { try? FileManager.default.removeItem(at: sessionDir) }
  }
  func wait(_ ms: Int = 400) async throws {
    try await Task.sleep(nanoseconds: UInt64(ms) * 1_000_000)
    if let failure { throw BrowserError.code(failure) }
  }
  func load() async throws {
    didLoad = false
    web.load(
      URLRequest(url: currentURL, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 20))
    for _ in 0..<65 {
      try await wait()
      if didLoad && web.url == currentURL { return }
    }
    throw BrowserError.code("navigation_unconfirmed")
  }
  func query(_ src: String) async throws -> [String: Any] {
    if let failure { throw BrowserError.code(failure) }
    let js = #"""
      const txt = e => (e?.innerText || "").trim()
      const vis = e => e.getClientRects().length && getComputedStyle(e).visibility === 'visible'
      const els = s => [...document.querySelectorAll(s)].filter(vis)
      const num = s => s.toUpperCase().replace(/^A/,"А").replace(/\s/g,"").replace(/[–—]/g,"-")
      const body = txt(document.body)
      const resources = performance.getEntriesByType('resource').filter(e=>['xmlhttprequest','fetch'].includes(e.initiatorType) &&
          e.name.startsWith('https://kad.arbitr.ru/'))
      if (resources.some(e=>e.responseStatus===429)) return {error:'limited'}
      if (resources.some(e=>e.responseStatus===403 || e.responseStatus===401)) return {error:'verification_required'}
      if (/капч[ауи]|подтвердите,? что вы|проверка на робота|введите (код|символы) с (картинки|изображения)|я не робот|captcha|проверку безопасности/i.test(body) ||
          els('iframe[src*="captcha" i], input[placeholder*="код с картинки" i]').length)
        return {error:"verification_required"}
      if (/слишком много запросов|превышен.*лимит|превышено (число|количество) запросов|слишком часто|доступ ограничен/i.test(body)) return {error:"limited"}
      if (/технические работы|сервис временно недоступен/i.test(body)) return {error:"site_unavailable"}
      const field = els('input[placeholder*="А50-5568"],#sug-cases input')[0]
      const find = els("button").find(e => txt(e)==="Найти")
      const results = els("#b-cases a.num_case")
      const top = el => { const r=el.getBoundingClientRect(); return el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)) }
      """#
    guard
      let v = try await web.callAsyncJavaScript(
        js + "\n" + src,
        arguments: ["key": key], in: nil, contentWorld: .page) as? [String: Any]
    else { throw BrowserError.code("invalid_dom") }
    if let failure = v["error"] as? String { throw BrowserError.code(failure) }
    return v
  }
  func observe(_ src: String, attempts: Int = 48) async throws -> [String: Any] {
    var last: [String: Any] = [:]
    for _ in 0..<attempts {
      last = try await query(src)
      if last["ok"] as? Bool == true { return last }
      try await wait()
    }
    throw BrowserError.code("unconfirmed")
  }
  func run(_ number: String, resume: ResumePlan? = nil) async throws {
    guard matches(number, #"^[АA][0-9]{1,3}[А-ЯA-Z]?-[0-9]{1,8}/[12][0-9]{3}$"#) else {
      throw BrowserError.code("invalid_number")
    }
    key = number.uppercased().replacingOccurrences(of: "^A", with: "А", options: .regularExpression)
    try await configure()
    phase = "home"
    try await load()
    _ = try await observe("return {ok:!!field && !!find}", attempts: 20)
    try await wait(1900)
    phase = "form"
    for _ in 0..<2 {
      let overlay = try await query(
        #"""
        const notification=els(".js-browsers")[0]
        const close=els(".b-promo_notification-popup-close, .js-browsers-popup-close").find(top)
        if (!close) return {closed:false}
        const message=txt(notification)
        if (notification && (!/браузер/i.test(message) || /безопасн|защит|подтверд|парол|авторизаци|требуется провер/i.test(message)))
          return {error:"unexpected_notice"}
        close.click()
        return {closed:true}
        """#)
      if overlay["closed"] as? Bool != true { break }
      try await wait(650)
    }
    let state = try await query(
      #"""
      if(!field || !find || results.length) return {error:"unexpected_form"}
      if (!top(field) || field.value) return {error:"field_not_empty_or_blocked"}
      field.focus()
      if (!document.execCommand("insertText",false,key)) return {error:"field_rejected"}
      field.dispatchEvent(new KeyboardEvent("keyup",{bubbles:true,key:key.slice(-1)}))
      return {ok:num(field.value)===key}
      """#)
    guard state["ok"] as? Bool == true else { throw BrowserError.code("field_rejected") }
    try await wait(800)
    let fieldState = try await query(
      #"""
      if (!field || num(field.value)!==key) return {error:"number_changed"}
      field.blur()
      return {field_after_blur:num(field.value)===key}
      """#)
    guard fieldState["field_after_blur"] as? Bool == true else {
      throw BrowserError.code("field_rejected")
    }
    try await wait(400)
    let posted = try await query(
      #"""
      if (!field || num(field.value)!==key || !find || !top(find) || find.disabled || results.length) {
        return {ok:false}
      }
      find.click()
      return {ok:true}
      """#)
    guard posted["ok"] as? Bool == true else { throw BrowserError.code("form_blocked") }
    report(["type": "progress", "phase": "search"])
    phase = "search"
    let row = try await observe(
      #"""
      const exact = results.filter(a=>num(txt(a))===key)
      if(exact.length>1) return {error:"ambiguous"}
      if(exact.length===1) return {ok:true,url:exact[0].href}
      if (/по вашему запросу дел не найдено/i.test(body)) return {error:"no_results"}
      return {ok:false}
      """#)
    guard let link = row["url"] as? String, let target = URL(string: link),
      link == home + String(target.path.dropFirst()), matches(target.path, cardPath)
    else {
      throw BrowserError.code("invalid_card")
    }
    if let resume, URL(string: resume.card)?.lastPathComponent.lowercased()
      != target.lastPathComponent.lowercased()
    {
      throw BrowserError.code("origin_mismatch")
    }
    currentURL = target
    report(["type": "progress", "phase": "card"])
    phase = "card"
    try await load()
    _ = try await observe(
      #"""
      const headings = els(".js-case-header-case_num")
      if (!headings.length || !els(".b-chrono-item-header").length) return {ok:false}
      return headings.some(e=>num(txt(e))===key) ? {ok:true} : {error:"number_mismatch"}
      """#)
    phase = "expand"
    try await wait(2500)
    if let resume {
      try await downloadAll(resume.documents, card: target)
    } else {
      try await collect(target)
    }
  }
  // Download only responses for this document in the same nonpersistent data store.
  private let maxSize = 25 * 1024 * 1024
  private var selected: String?
  private var actual: URL?
  private var destination: URL?
  private var transfer: WKDownload?
  private var received = false
  private var expectedSize: Int64 = -1
  private var htmlCount = 0
  private var terminalHTML = false
  private var intermediate: URL?
  private var sentDocumentForm = false

  func identity(_ u: URL?) -> String? {
    guard let u, u.absoluteString.hasPrefix(home), u.absoluteString.count <= 1100,
      u.fragment == nil,
      ["", "isaddstamp=true", "isaddstamp=false"].contains((u.query ?? "").lowercased()),
      !matches(u.absoluteString, "%(2f|5c|2e|25)"),
      !u.path.contains(".."),
      matches(
        u.path,
        #"^/(Kad/PdfDocument|Document/Pdf)/[a-f0-9-]{36}/[a-f0-9-]{36}/[a-zа-яё0-9][a-zа-яё0-9_()., -]{1,225}[.]pdf$"#
      )
    else { return nil }
    let fields = u.path.split(separator: "/")
    guard fields.count == 5, matches("/Card/" + fields[2], cardPath),
      matches("/Card/" + fields[3], cardPath)
    else { return nil }
    return String(fields[2] + "/" + fields[3]).lowercased()
  }
  func isSelected(_ url: URL?) -> Bool {
    return selected != nil && identity(url) == selected
  }
  func webView(
    _ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload
  ) {
    guard isSelected(navigationResponse.response.url) else {
      download.cancel { _ in }
      failure = "origin_mismatch"
      return
    }
    transfer = download
    download.delegate = self
  }
  func download(
    _ download: WKDownload, decideDestinationUsing response: URLResponse,
    suggestedFilename: String, completionHandler: @escaping (URL?) -> Void
  ) {
    guard download === transfer, isSelected(response.url), let http = response as? HTTPURLResponse,
      http.statusCode == 200, response.url == actual, response.expectedContentLength <= maxSize,
      let output = destination, !FileManager.default.fileExists(atPath: output.path)
    else {
      failure = "origin_mismatch"
      completionHandler(nil)
      return
    }
    completionHandler(output)
  }
  func download(
    _ download: WKDownload, willPerformHTTPRedirection response: HTTPURLResponse,
    newRequest request: URLRequest, decisionHandler: @escaping (WKDownload.RedirectPolicy) -> Void
  ) {
    // The complete response has already been verified. No more redirects.
    failure = "origin_mismatch"
    decisionHandler(.cancel)
  }
  func downloadDidFinish(_ download: WKDownload) {
    if download === transfer { received = true }
  }
  func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
    if download === transfer { failure = failure ?? "network_error" }
  }

  func save(_ url: URL, index: Int) async throws {
    guard let dir = sessionDir, let id = identity(url) else {
      throw BrowserError.code("invalid_document")
    }
    let out = dir.appendingPathComponent(UUID().uuidString + ".pdf")
    selected = id
    actual = nil
    expectedSize = -1
    transfer = nil
    destination = out
    received = false
    failure = nil
    htmlCount = 0
    terminalHTML = false
    didLoad = false
    sentDocumentForm = false
    intermediate = nil
    defer {
      if !received { transfer?.cancel { _ in } }
      selected = nil
      transfer = nil
      destination = nil
      try? FileManager.default.removeItem(at: out)
    }
    let request = URLRequest(
      url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 32)
    web.load(request)
    for tick in 0..<210 {
      try await wait(200)
      if received { break }
      if htmlCount > 0 && didLoad && actual == nil && !web.isLoading && isSelected(web.url)
        && tick % 5 == 0
      {
        _ = try await query("return {ok:true}")
        if (terminalHTML || tick >= 160) && actual == nil {
          throw BrowserError.code("unexpected_html")
        }
      }
      if let attr = try? FileManager.default.attributesOfItem(atPath: out.path),
        let size = attr[.size] as? NSNumber, size.intValue > maxSize
      {
        throw BrowserError.code("document_too_large")
      }
    }
    if htmlCount > 0 && actual == nil { throw BrowserError.code("unexpected_html") }
    guard received, let actual, isSelected(actual) else { throw BrowserError.code("network_error") }
    let attrs = try FileManager.default.attributesOfItem(atPath: out.path)
    guard attrs[.type] as? FileAttributeType == .typeRegular, let size = attrs[.size] as? NSNumber,
      size.intValue > 0, size.intValue <= maxSize,
      expectedSize < 0 || size.int64Value == expectedSize
    else { throw BrowserError.code("invalid_pdf") }
    let data = try Data(contentsOf: out)
    guard data.count == size.intValue, data.starts(with: Data("%PDF-".utf8)) else {
      throw BrowserError.code("invalid_pdf")
    }
    let digest = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    report([
      "type": "pdf", "index": index, "bytes": data.base64EncodedString(), "size": data.count,
      "sha256": digest, "source": actual.absoluteString, "fresh": true, "http_status": 200,
    ])
  }
  func collect(_ card: URL) async throws {
    report(["type": "progress", "phase": "chronology"])
    phase = "chronology"
    let source = scriptChronology + "\n" + scriptBatch
    guard
      var reportData = try await web.callAsyncJavaScript(
        source, arguments: ["key": key, "card": card.absoluteString],
        in: nil, contentWorld: .defaultClient) as? [String: Any]
    else { throw BrowserError.code("invalid_dom") }
    if let error = reportData["error"] as? String {
      pager = reportData["lastNav"] as? [String: Any]
      throw BrowserError.code(error)
    }
    guard let pages = reportData["pages"] as? [[String: Any]],
      let headers = reportData["headers"] as? [[String: Any]],
      !pages.isEmpty
    else { throw BrowserError.code("incomplete") }
    var all = [[String: Any]]()
    for page in pages {
      guard let links = page["links"] as? [[String: Any]] else {
        throw BrowserError.code("schema_changed")
      }
      all.append(contentsOf: links)
    }
    all.append(contentsOf: headers)
    var seen = Set<String>()
    var documents = [ResumePlan.Document]()
    for link in all {
      guard let raw = link["url"] as? String, let url = URL(string: raw), let id = identity(url),
        id.hasPrefix(card.lastPathComponent.lowercased() + "/")
      else { throw BrowserError.code("invalid_document") }
      if seen.insert(id).inserted {
        documents.append(.init(index: documents.count + 1, url: raw))
      }
    }
    reportData["type"] = "index"
    reportData["card"] = card.absoluteString
    reportData["number"] = key
    reportData["provider"] = "webkit"
    report(reportData)
    try await downloadAll(documents, card: card)
  }

  func validate(_ documents: [ResumePlan.Document], card: URL) throws -> [(Int, URL)] {
    guard !documents.isEmpty else { throw BrowserError.code("no_confirmed_documents") }
    var ids = Set<String>()
    var indices = Set<Int>()
    return try documents.map { item in
      guard (1...99999999).contains(item.index), indices.insert(item.index).inserted,
        let url = URL(string: item.url), let id = identity(url),
        id.hasPrefix(card.lastPathComponent.lowercased() + "/"), ids.insert(id).inserted
      else { throw BrowserError.code("invalid_document") }
      return (item.index, url)
    }
  }

  func downloadAll(_ documents: [ResumePlan.Document], card: URL) async throws {
    phase = "download"
    // Validate the entire list before requesting any document. Sparse indices
    // refer to the original catalogue, never to the position in the retry list.
    let tasks = try validate(documents, card: card)
    for (position, task) in tasks.enumerated() {
      let (index, url) = task
      if position > 0 { try await wait(1100) }
      for attempt in 0...1 {
        do {
          try await save(url, index: index)
          break
        } catch BrowserError.code(let code)
          where ["invalid_pdf", "document_unavailable", "document_too_large", "network_error"]
          .contains(code)
        {
          failure = nil
          if code == "network_error" && attempt == 0 {
            try await wait(3000)
            continue
          }
          report(["type": "unavailable", "code": code, "index": index])
          break
        }
      }
    }
    report(["type": "end", "count": tasks.count])
  }
  func failed(_ error: Error) {
    var code = "native_\((error as NSError).code)"
    if case BrowserError.code(let description) = error { code = description }
    if code.hasPrefix("native_") || code.hasPrefix("connection_") || code.hasPrefix("navigation_") {
      code = "browser_error"
    }
    if code == "http_429" { code = "limited" }
    if code == "http_401" || code == "http_403" { code = "verification_required" }
    if code.hasPrefix("http_") { code = "site_unavailable" }
    var errorData: [String: Any] = ["type": "error", "phase": phase, "code": code]
    if let pager { errorData["pager"] = pager }
    report(errorData)
  }
}
@main struct Entry {
  @MainActor static func main() {
    let app = NSApplication.shared
    app.setActivationPolicy(.prohibited)
    let browser = CaseBrowser()
    Task { @MainActor in
      do {
        let args = CommandLine.arguments
        guard args.count == 2 || (args.count == 3 && args[2] == "--resume") else {
          throw BrowserError.code("invalid_arguments")
        }
        let plan = args.count == 3 ? try ResumePlan.read() : nil
        try await browser.run(args[1], resume: plan)
      } catch {
        browser.failed(error)
        browser.stop()
        exit(1)
      }
      browser.stop()
      exit(0)
    }
    app.run()
  }
}
