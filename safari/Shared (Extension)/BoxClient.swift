// Envoi d'une page a la box coeos-brain, depuis la partie native de l'extension.
//
// Le popup de l'extension remet l'adresse, le titre et le HTML de la page ; ce code
// lit le jeton du bouton dans l'administration de la box (GET :8080/api/pin, ouvert
// en mode ouvert), puis poste la page sur /clip, comme le favori « Memoriser ».
// Une requete native ne porte pas d'en-tete Origin : la box la voit comme locale.

import Foundation

struct ClipRequest: Sendable {
    let host: String
    let url: String
    let title: String
    let html: String

    init(message: [String: Any]) {
        host = message["host"] as? String ?? ""
        url = message["url"] as? String ?? ""
        title = message["title"] as? String ?? ""
        html = message["html"] as? String ?? ""
    }
}

enum BoxClient {
    static let defaultHost = "http://nautilus.local"
    static let adminPort = 8080

    /// « 1.0 (build 3) », lu dans le bundle qui execute ce code.
    static var version: String {
        let info = Bundle.main.infoDictionary ?? [:]
        let short = info["CFBundleShortVersionString"] as? String ?? "dev"
        let build = info["CFBundleVersion"] as? String ?? "?"
        return "\(short) (build \(build))"
    }

    /// « nautilus.local », « http://nautilus.local/ » -> composants http://nautilus.local
    static func base(_ host: String) -> URLComponents? {
        var text = host.trimmingCharacters(in: .whitespacesAndNewlines)
        if text.isEmpty { text = defaultHost }
        if !text.lowercased().hasPrefix("http://") && !text.lowercased().hasPrefix("https://") {
            text = "http://" + text
        }
        guard var comps = URLComponents(string: text), let name = comps.host, !name.isEmpty else {
            return nil
        }
        comps.path = ""
        comps.query = nil
        comps.fragment = nil
        return comps
    }

    /// Reponse pour le popup : {status, body, version} ou {error, version}.
    static func clip(_ req: ClipRequest, session: URLSession = .shared) async -> [String: Any] {
        guard let base = base(req.host) else {
            return ["error": "Adresse de la box invalide : \(req.host)", "version": version]
        }
        let label = base.host ?? req.host

        var admin = base
        admin.port = adminPort
        admin.path = "/api/pin"
        let token: String
        do {
            var get = URLRequest(url: admin.url!, timeoutInterval: 10)
            get.setValue("application/json", forHTTPHeaderField: "Accept")
            let (data, response) = try await session.data(for: get)
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            guard code == 200,
                  let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let value = obj["token"] as? String, !value.isEmpty else {
                return ["error": "L'administration de la box (\(label):\(adminPort)) n'a pas donné "
                        + "le jeton du bouton (réponse \(code)).", "version": version]
            }
            token = value
        } catch {
            return ["error": "La box \(label) ne répond pas : \(error.localizedDescription)",
                    "version": version]
        }

        var clip = base
        clip.path = "/clip"
        var post = URLRequest(url: clip.url!, timeoutInterval: 120)
        post.httpMethod = "POST"
        post.setValue("application/json", forHTTPHeaderField: "Content-Type")
        post.setValue(token, forHTTPHeaderField: "X-Clip-Token")
        do {
            post.httpBody = try JSONSerialization.data(withJSONObject: [
                "url": req.url, "title": req.title, "html": req.html,
            ])
            let (data, response) = try await session.data(for: post)
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            let body = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
                ?? ["error": "réponse illisible de la box (\(code))"]
            return ["status": code, "body": body, "version": version]
        } catch {
            return ["error": "La box \(label) ne répond pas : \(error.localizedDescription)",
                    "version": version]
        }
    }
}
