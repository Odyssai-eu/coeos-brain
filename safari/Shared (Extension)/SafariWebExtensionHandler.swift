// Partie native de l'extension : recoit la page du popup (browser.runtime.sendNativeMessage)
// et la poste a la box (BoxClient.swift).

import SafariServices

final class SafariWebExtensionHandler: NSObject, NSExtensionRequestHandling {

    func beginRequest(with context: NSExtensionContext) {
        let item = context.inputItems.first as? NSExtensionItem
        let message = item?.userInfo?[SFExtensionMessageKey] as? [String: Any] ?? [:]
        let request = ClipRequest(message: message)
        nonisolated(unsafe) let context = context
        Task {
            let reply = await BoxClient.clip(request)
            let response = NSExtensionItem()
            response.userInfo = [SFExtensionMessageKey: reply]
            context.completeRequest(returningItems: [response], completionHandler: nil)
        }
    }
}
