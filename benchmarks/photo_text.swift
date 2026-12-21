// Local diagnostic only. Feed the public, content-addressed photo review directory.
import CryptoKit
import Foundation
import Vision

struct Observation: Codable {
    let sha256: String
    let revision: Int
    let lines: [String]
}

enum InputError: Error {
    case unexpectedImage
    case invalidArguments
}

func observe(_ url: URL) throws -> Data {
    let bytes = try Data(contentsOf: url, options: .mappedIfSafe)
    let digest = SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
    guard digest == url.deletingPathExtension().lastPathComponent else {
        throw InputError.unexpectedImage
    }
    let request = VNRecognizeTextRequest()
    request.revision = VNRecognizeTextRequestRevision3
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["en-US"]
    request.usesLanguageCorrection = false
    try VNImageRequestHandler(data: bytes).perform([request])
    let texts = (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.sortedKeys]
    return try encoder.encode(Observation(sha256: digest, revision: request.revision, lines: texts))
}

guard CommandLine.arguments.count == 2 else { throw InputError.invalidArguments }
let folder = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
let urls = try FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)
for url in urls.sorted(by: { $0.lastPathComponent < $1.lastPathComponent }) {
    guard ["webp", "jpeg", "png"].contains(url.pathExtension) else { continue }
    try autoreleasepool {
        var line = try observe(url)
        line.append(10)
        FileHandle.standardOutput.write(line)
    }
}
