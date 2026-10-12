// Local OCR only. This helper never captures a screen or sends input.
import Foundation
import ImageIO
import Vision
import CoreGraphics

struct Failure: Error { let message: String }

do {
    guard CommandLine.arguments.count == 2,
          let source = CGImageSourceCreateWithURL(URL(fileURLWithPath: CommandLine.arguments[1]) as CFURL, nil),
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
        throw Failure(message: "usage: ocr <saved screenshot.png>")
    }
    let width = image.width, height = image.height
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    request.usesLanguageCorrection = false
    try VNImageRequestHandler(cgImage: image, orientation: .up).perform([request])
    var rgba = [UInt8](repeating: 0, count: width * height * 4)
    let lines: [[String: Any]] = try rgba.withUnsafeMutableBytes { storage in
        guard let context = CGContext(data: storage.baseAddress, width: width, height: height,
            bitsPerComponent: 8, bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(),
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else {
            throw Failure(message: "cannot decode pixels")
        }
        context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
        let pixels = storage.bindMemory(to: UInt8.self)
        return (request.results ?? []).compactMap { observation in
            guard let candidate = observation.topCandidates(1).first else { return nil }
            let rect = observation.boundingBox
            let x = max(0, Int(rect.minX * Double(width)))
            let y = max(0, Int((1 - rect.maxY) * Double(height)))
            let right = min(width, Int(ceil(rect.maxX * Double(width))))
            let bottom = min(height, Int(ceil((1 - rect.minY) * Double(height))))
            var red = 0, total = 0
            for row in y..<max(y, bottom) {
                for col in x..<max(x, right) {
                    let offset = (row * width + col) * 4
                    let r = Int(pixels[offset]), g = Int(pixels[offset + 1]), b = Int(pixels[offset + 2])
                    if r > 150 && r > g + 65 && r > b + 45 { red += 1 }
                    total += 1
                }
            }
            var symbols: [[String: Any]] = []
            for index in candidate.string.indices {
                let next = candidate.string.index(after: index)
                if let symbol = try? candidate.boundingBox(for: index..<next) {
                    let b = symbol.boundingBox
                    let sx = max(0, min(width, Int(b.minX * Double(width))))
                    let sy = max(0, min(height, Int((1 - b.maxY) * Double(height))))
                    let ex = max(sx, min(width, Int(ceil(b.maxX * Double(width)))))
                    let ey = max(sy, min(height, Int(ceil((1 - b.minY) * Double(height)))))
                    var dark = 0
                    for row in sy..<ey { for col in sx..<ex {
                        let offset = (row * width + col) * 4
                        if pixels[offset] < 100 && pixels[offset + 1] < 100 && pixels[offset + 2] < 100 { dark += 1 }
                    } }
                    symbols.append(["text": String(candidate.string[index]),
                        "darkRatio": Double(dark) / Double(max(1, (ex - sx) * (ey - sy))),
                        "box": [b.minX * Double(width), (1 - b.maxY) * Double(height), b.width * Double(width), b.height * Double(height)]])
                }
            }
            return ["text": candidate.string, "confidence": candidate.confidence, "symbols": symbols,
                "box": [Double(x), Double(y), Double(right - x), Double(bottom - y)],
                "redRatio": Double(red) / Double(max(1, total))]
        }
    }
    let data = try JSONSerialization.data(withJSONObject: ["width": width, "height": height, "lines": lines])
    FileHandle.standardOutput.write(data)
} catch {
    FileHandle.standardError.write(Data("OCR failed: \(error)\n".utf8))
    exit(1)
}
