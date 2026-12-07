// Fenetre de l'app : dit si l'extension est activee dans Safari, affiche la version,
// et interroge la box au lancement. Cette requete fait aussi apparaitre, une fois,
// la demande d'acces au reseau local de macOS ou d'iOS, avant le premier envoi.

import WebKit

#if os(iOS)
import UIKit
typealias PlatformViewController = UIViewController
#elseif os(macOS)
import Cocoa
import SafariServices
typealias PlatformViewController = NSViewController
#endif

let extensionBundleIdentifier = "eu.odyssai.coeos-memoriser.Extension"
// Adresse par defaut de l'extension ; celle du popup peut differer (ses reglages).
let defaultBoxURL = URL(string: "http://nautilus.local/health")!

func appVersion() -> String {
    let info = Bundle.main.infoDictionary ?? [:]
    let short = info["CFBundleShortVersionString"] as? String ?? "dev"
    let build = info["CFBundleVersion"] as? String ?? "?"
    return "\(short) (build \(build))"
}

func jsString(_ text: String) -> String {
    let data = try? JSONSerialization.data(withJSONObject: [text])
    let array = data.flatMap { String(data: $0, encoding: .utf8) } ?? "[\"\"]"
    return String(array.dropFirst().dropLast())
}

class ViewController: PlatformViewController, WKNavigationDelegate, WKScriptMessageHandler {

    @IBOutlet var webView: WKWebView!

    override func viewDidLoad() {
        super.viewDidLoad()

        self.webView.navigationDelegate = self

#if os(iOS)
        self.webView.scrollView.isScrollEnabled = false
#endif

        self.webView.configuration.userContentController.add(self, name: "controller")

        self.webView.loadFileURL(Bundle.main.url(forResource: "Main", withExtension: "html")!, allowingReadAccessTo: Bundle.main.resourceURL!)
    }

    func probeBox(_ webView: WKWebView) {
        var request = URLRequest(url: defaultBoxURL, timeoutInterval: 10)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        let host = defaultBoxURL.host ?? ""
        URLSession.shared.dataTask(with: request) { _, response, error in
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            let ok = error == nil && code == 200
            let text = ok ? "Box joignable : \(host)"
                : "Box \(host) injoignable : \(error?.localizedDescription ?? "réponse \(code)")"
            DispatchQueue.main.async {
                webView.evaluateJavaScript("box(\(ok), \(jsString(text)))")
            }
        }.resume()
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        webView.evaluateJavaScript("version(\(jsString(appVersion())))")
        probeBox(webView)
#if os(iOS)
        webView.evaluateJavaScript("show('ios')")
#elseif os(macOS)
        webView.evaluateJavaScript("show('mac')")

        SFSafariExtensionManager.getStateOfSafariExtension(withIdentifier: extensionBundleIdentifier) { (state, error) in
            guard let state = state, error == nil else {
                // Insert code to inform the user that something went wrong.
                return
            }

            DispatchQueue.main.async {
                webView.evaluateJavaScript("show('mac', \(state.isEnabled))")
            }
        }
#endif
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
#if os(macOS)
        if (message.body as! String != "open-preferences") {
            return
        }

        SFSafariApplication.showPreferencesForExtension(withIdentifier: extensionBundleIdentifier) { error in
            guard error == nil else {
                // Insert code to inform the user that something went wrong.
                return
            }

            DispatchQueue.main.async {
                NSApp.terminate(self)
            }
        }
#endif
    }

}
