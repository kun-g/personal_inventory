// macOS 14+: export the full-frame foreground mask, retaining source pixels for hole filling.
// Usage: cutout <preview.jpg> <output-directory>
import CoreImage
import Foundation
import ImageIO
import Vision

struct Failure: Error, CustomStringConvertible { let description: String }

func run() throws {
    guard CommandLine.arguments.count == 3 else {
        throw Failure(description: "usage: cutout <preview.jpg> <output-directory>")
    }
    let input = URL(fileURLWithPath: CommandLine.arguments[1])
    let output = URL(fileURLWithPath: CommandLine.arguments[2], isDirectory: true)
    try FileManager.default.createDirectory(at: output, withIntermediateDirectories: true)
    guard let source = CGImageSourceCreateWithURL(input as CFURL, nil),
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
        throw Failure(description: "cannot decode preview")
    }
    // Application previews are already orientation-corrected.
    let handler = VNImageRequestHandler(cgImage: image, orientation: .up)
    let request = VNGenerateForegroundInstanceMaskRequest()
    try handler.perform([request])
    var count = 0
    if let result = request.results?.first {
        count = result.allInstances.count
        if count > 0 {
            let mask = try result.generateScaledMaskForImage(forInstances: result.allInstances, from: handler)
            guard let space = CGColorSpace(name: CGColorSpace.sRGB) else {
                throw Failure(description: "no sRGB color space")
            }
            try CIContext().writePNGRepresentation(of: CIImage(cvPixelBuffer: mask),
                to: output.appendingPathComponent("mask.png"), format: .RGBA8, colorSpace: space)
        }
    }
    let data = try JSONSerialization.data(withJSONObject: ["instance_count": count])
    FileHandle.standardOutput.write(data)
}

do { try run() } catch {
    FileHandle.standardError.write("cutout: \(error)\n".data(using: .utf8)!)
    exit(1)
}
