// Foreground instance cutout with macOS Vision (same source as iOS "Lift subject").
// Usage: cutout <input-image> <output-dir>
// Writes instance-N.png (each instance, cropped to its extent, transparent background),
// subject.png (all instances merged, cropped) and prints a JSON summary to stdout.
import CoreImage
import Foundation
import ImageIO
import UniformTypeIdentifiers
import Vision

struct Failure: Error, CustomStringConvertible { let description: String }

func writePNG(_ image: CIImage, to url: URL, context: CIContext) throws {
    guard let space = CGColorSpace(name: CGColorSpace.sRGB) else { throw Failure(description: "no sRGB") }
    try context.writePNGRepresentation(of: image, to: url, format: .RGBA8, colorSpace: space)
}

func run() throws {
    let args = CommandLine.arguments
    guard args.count == 3 else { throw Failure(description: "usage: cutout <input-image> <output-dir>") }
    let input = URL(fileURLWithPath: args[1])
    let outDir = URL(fileURLWithPath: args[2], isDirectory: true)
    try FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)
    let started = Date()

    guard let source = CGImageSourceCreateWithURL(input as CFURL, nil),
          let cgImage = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
        throw Failure(description: "cannot decode \(input.path)")
    }
    let props = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any]
    let raw = (props?[kCGImagePropertyOrientation] as? UInt32) ?? 1
    let orientation = CGImagePropertyOrientation(rawValue: raw) ?? .up

    let request = VNGenerateForegroundInstanceMaskRequest()
    let handler = VNImageRequestHandler(cgImage: cgImage, orientation: orientation)
    let visionStart = Date()
    try handler.perform([request])
    let visionMs = Date().timeIntervalSince(visionStart) * 1000

    let context = CIContext()
    var instances: [[String: Any]] = []
    var subjectWritten = false
    if let observation = request.results?.first {
        let all = observation.allInstances
        for index in all.sorted() {
            let buffer = try observation.generateMaskedImage(
                ofInstances: IndexSet(integer: index), from: handler, croppedToInstancesExtent: true)
            let image = CIImage(cvPixelBuffer: buffer)
            let name = "instance-\(index).png"
            try writePNG(image, to: outDir.appendingPathComponent(name), context: context)
            // Mask area as a fraction of the full frame, for "subject too small" detection.
            let mask = try observation.generateScaledMaskForImage(forInstances: IndexSet(integer: index), from: handler)
            let maskImage = CIImage(cvPixelBuffer: mask)
            let full = maskImage.extent.width * maskImage.extent.height
            var coverage = 0.0
            if let avg = CIFilter(name: "CIAreaAverage", parameters: [kCIInputImageKey: maskImage, kCIInputExtentKey: CIVector(cgRect: maskImage.extent)])?.outputImage {
                var px = [Float](repeating: 0, count: 4)
                context.render(avg, toBitmap: &px, rowBytes: 16, bounds: CGRect(x: 0, y: 0, width: 1, height: 1), format: .RGBAf, colorSpace: nil)
                coverage = Double(px[0])
            }
            instances.append(["index": index, "file": name, "width": Int(image.extent.width),
                              "height": Int(image.extent.height), "coverage": coverage, "frame_pixels": Int(full)])
        }
        if !all.isEmpty {
            let buffer = try observation.generateMaskedImage(ofInstances: all, from: handler, croppedToInstancesExtent: true)
            try writePNG(CIImage(cvPixelBuffer: buffer), to: outDir.appendingPathComponent("subject.png"), context: context)
            subjectWritten = true
        }
    }
    let summary: [String: Any] = [
        "input": input.path, "instances": instances, "instance_count": instances.count,
        "subject": subjectWritten ? "subject.png" : NSNull(),
        "vision_ms": Int(visionMs), "total_ms": Int(Date().timeIntervalSince(started) * 1000),
    ]
    let data = try JSONSerialization.data(withJSONObject: summary, options: [.sortedKeys])
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write("\n".data(using: .utf8)!)
}

do { try run() } catch {
    FileHandle.standardError.write("cutout: \(error)\n".data(using: .utf8)!)
    exit(1)
}
