// Optional local OCR for an authorized public product PDF page, one PNG per line.
// Keep page boundaries. Never silently substitute OCR for native text.
import Foundation
import Vision

enum ScanError: Error { case malformed }
let encoder = JSONEncoder()
while let input = readLine() {
    try autoreleasepool {
        guard let data = Data(base64Encoded: input) else { throw ScanError.malformed }
        let request = VNRecognizeTextRequest()
        request.revision = VNRecognizeTextRequestRevision3
        request.recognitionLevel = .accurate
        request.recognitionLanguages = ["zh-Hans", "en-US"]
        request.usesLanguageCorrection = false
        try VNImageRequestHandler(data: data).perform([request])
        let texts = (request.results ?? []).compactMap { result -> String? in
            guard let text = result.topCandidates(1).first, text.confidence >= 0.3 else { return nil }
            return text.string
        }
        var line = try encoder.encode(texts)
        line.append(10)
        FileHandle.standardOutput.write(line)
    }
}
