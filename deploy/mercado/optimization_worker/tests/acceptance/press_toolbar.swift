// Press the pinned extension in the isolated Chrome for Testing process.
import Cocoa
import ApplicationServices

func attribute(_ element: AXUIElement, _ key: String) -> CFTypeRef? {
    var value: CFTypeRef?
    AXUIElementCopyAttributeValue(element, key as CFString, &value)
    return value
}

func pressToolbar(_ element: AXUIElement, depth: Int = 0) -> Bool {
    guard depth < 20 else { return false }
    let role = attribute(element, "AXRole") as? String
    let name = attribute(element, "AXDescription") as? String ?? ""
    if role == "AXPopUpButton", name.contains("SHEIN 运营中心绑定版") {
        return AXUIElementPerformAction(element, "AXPress" as CFString) == .success
    }
    return (attribute(element, "AXChildren") as? [AXUIElement] ?? [])
        .contains { pressToolbar($0, depth: depth + 1) }
}

guard CommandLine.arguments.count == 2, let pid = Int32(CommandLine.arguments[1]) else { exit(2) }
exit(pressToolbar(AXUIElementCreateApplication(pid)) ? 0 : 1)
