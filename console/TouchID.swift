// One process and one new authentication context per signed operation.
import CryptoKit
import Foundation
import LocalAuthentication
import Security

enum Failure: Error { case unavailable, rejected, invalid }
typealias Key = SecureEnclave.P256.Signing.PrivateKey

func output(_ data: [String: String]) throws {
    let json = try JSONSerialization.data(withJSONObject: data)
    FileHandle.standardOutput.write(json)
}

func run() throws {
    let context = LAContext()
    defer { context.invalidate() }
    context.localizedFallbackTitle = ""
    context.touchIDAuthenticationAllowableReuseDuration = 0
    var error: NSError?
    let available = context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: &error)
    guard CommandLine.arguments.count == 2 else { throw Failure.invalid }
    let mode = CommandLine.arguments[1]
    if mode == "check" {
        try output(["secureEnclave": SecureEnclave.isAvailable ? "yes" : "no",
                    "touchID": available && context.biometryType == .touchID ? "yes" : "no"])
        return
    }
    guard available, context.biometryType == .touchID, SecureEnclave.isAvailable else {
        throw Failure.unavailable
    }
    let incoming = FileHandle.standardInput.readDataToEndOfFile()
    guard incoming.count <= 16384,
          let values = try JSONSerialization.jsonObject(with: incoming) as? [String:String],
          let label = values["label"], !label.isEmpty, label.utf8.count <= 240,
          label.utf8.allSatisfy({ (32...126).contains($0) }),
          let raw = values["message"], let message = Data(base64Encoded: raw),
          !message.isEmpty, message.count <= 2048 else { throw Failure.invalid }
    let gate = DispatchSemaphore(value: 0)
    var approved = false
    context.evaluatePolicy(.deviceOwnerAuthenticationWithBiometrics,
                           localizedReason: "Eden Control · " + label) { result, _ in
        approved = result
        gate.signal()
    }
    guard gate.wait(timeout: .now()+30) == .success, approved else { throw Failure.rejected }
    let key: Key
    if mode == "enroll" {
        guard let acl = SecAccessControlCreateWithFlags(nil,
                 kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
                 [.privateKeyUsage, .biometryCurrentSet], nil) else { throw Failure.unavailable }
        key = try Key(compactRepresentable: false, accessControl: acl, authenticationContext: context)
    } else {
        guard mode == "sign", let blob = values["wrapped"],
              let representation = Data(base64Encoded: blob) else { throw Failure.invalid }
        key = try Key(dataRepresentation: representation, authenticationContext: context)
    }
    let signature = try key.signature(for: message)
    guard key.publicKey.isValidSignature(signature, for: message) else { throw Failure.invalid }
    var reply = ["signature": signature.derRepresentation.base64EncodedString(),
                 "pem": key.publicKey.pemRepresentation]
    if mode == "enroll" { reply["wrapped"] = key.dataRepresentation.base64EncodedString() }
    try output(reply)
}

do { try run() } catch {
    FileHandle.standardError.write(Data("Touch ID unavailable, cancelled or rejected.\n".utf8))
    exit(1)
}
