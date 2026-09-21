import Foundation
import AVFoundation
import CoreImage
import Metal

struct Clock: Decodable {
    let center: [Double]; let radius: Double; let seconds: Double
    let rate: Double?; let stop_after: Double?; let second_hand: Bool?
}
struct Camera: Decodable { let zoom: [Double]; let focus: [Double]; let clock: Clock? }
struct Plate: Decodable {
    let path: String; let endFrame: Int; let startFrame: Int?; let camera: Camera?
}
struct Job: Decodable { let width: Int; let height: Int; let fps: Int; let frames: Int; let pictures: [Plate]; let captions: [Plate] }
enum RenderError: Error { case message(String) }
let args = CommandLine.arguments
let job = try JSONDecoder().decode(Job.self, from: Data(contentsOf: URL(fileURLWithPath: args[1])))
let output = URL(fileURLWithPath: args[2])
let count = args.count > 3 ? min(job.frames, Int(args[3])!) : job.frames
guard !FileManager.default.fileExists(atPath: output.path) else { throw RenderError.message("Output already exists") }
guard let device = MTLCreateSystemDefaultDevice() else { throw RenderError.message("Metal unavailable") }
let color = CGColorSpace(name: CGColorSpace.sRGB)!
let context = CIContext(mtlDevice: device, options: [.cacheIntermediates: false, .workingColorSpace: color])
let bounds = CGRect(x: 0, y: 0, width: job.width, height: job.height)

func loadImage(_ path: String) throws -> CIImage {
    if !path.hasSuffix(".ppm") {
        guard let image = CIImage(contentsOf: URL(fileURLWithPath: path)) else { throw RenderError.message("Cannot load " + path) }
        return image
    }
    let bytes = try Data(contentsOf: URL(fileURLWithPath: path), options: .mappedIfSafe)
    var offset = 0
    func token() -> String {
        while bytes[offset] == 10 || bytes[offset] == 13 || bytes[offset] == 32 { offset += 1 }
        let start = offset
        while bytes[offset] != 10 && bytes[offset] != 13 && bytes[offset] != 32 { offset += 1 }
        return String(data: bytes.subdata(in: start..<offset), encoding: .ascii)!
    }
    guard token() == "P6", let width = Int(token()), let height = Int(token()), token() == "255" else { throw RenderError.message("Unsupported PPM") }
    offset += 1
    let data = bytes.subdata(in: offset..<bytes.count)
    guard data.count == width * height * 3,
          let provider = CGDataProvider(data: data as CFData),
          let cg = CGImage(width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 24, bytesPerRow: width*3,
                           space: color, bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.none.rawValue), provider: provider,
                           decode: nil, shouldInterpolate: true, intent: .defaultIntent) else { throw RenderError.message("Invalid PPM pixels") }
    return CIImage(cgImage: cg)
}

let writer = try AVAssetWriter(outputURL: output, fileType: .mp4)
let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
    AVVideoCodecKey: AVVideoCodecType.h264,
    AVVideoWidthKey: job.width, AVVideoHeightKey: job.height,
    AVVideoCompressionPropertiesKey: [AVVideoAverageBitRateKey: job.width >= 1080 ? 8_000_000 : 1_500_000,
                                     AVVideoProfileLevelKey: AVVideoProfileLevelH264HighAutoLevel,
                                     AVVideoExpectedSourceFrameRateKey: job.fps,
                                     AVVideoMaxKeyFrameIntervalKey: job.fps * 2]
])
input.expectsMediaDataInRealTime = false
let adapter = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
    kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
    kCVPixelBufferWidthKey as String: job.width, kCVPixelBufferHeightKey as String: job.height,
    kCVPixelBufferMetalCompatibilityKey as String: true,
    kCVPixelBufferIOSurfacePropertiesKey as String: [:]
])
writer.add(input)
guard writer.startWriting() else { throw writer.error ?? RenderError.message("Writer start failed") }
writer.startSession(atSourceTime: .zero)
var pictureIndex = 0, captionIndex = 0
var picture = try loadImage(job.pictures[0].path)
var caption = try loadImage(job.captions[0].path)
var cachedClockKey = ""
var cachedClockImage: CIImage?
let started = Date()
for frame in 0..<count {
    try autoreleasepool {
        while frame >= job.pictures[pictureIndex].endFrame {
            pictureIndex += 1
            picture = try loadImage(job.pictures[pictureIndex].path)
        }
        while frame >= job.captions[captionIndex].endFrame {
            captionIndex += 1
            caption = try loadImage(job.captions[captionIndex].path)
        }
        while !input.isReadyForMoreMediaData {
            if writer.status == .failed { throw writer.error ?? RenderError.message("Writer failed") }
            usleep(1000)
        }
        var buffer: CVPixelBuffer?
        guard let pool = adapter.pixelBufferPool,
              CVPixelBufferPoolCreatePixelBuffer(nil, pool, &buffer) == kCVReturnSuccess,
              let buffer = buffer else { throw RenderError.message("Pixel buffer allocation failed") }
        let t = Double(frame) / Double(job.fps)
        let plate = job.pictures[pictureIndex]
        let first = plate.startFrame ?? (pictureIndex == 0 ? 0 : job.pictures[pictureIndex-1].endFrame)
        let progress = Double(frame - first) / Double(max(1, plate.endFrame - first - 1))
        let eased = progress * progress * (3 - 2 * progress)
        let camera = plate.camera
        let zoom = (camera?.zoom[0] ?? 1.0) + ((camera?.zoom[1] ?? 1.0) - (camera?.zoom[0] ?? 1.0)) * eased
        var source = picture
        if let clock = camera?.clock {
            let elapsed = min(Double(frame-first)/Double(job.fps), clock.stop_after ?? Double.greatestFiniteMagnitude)
            let clockKey = "\(pictureIndex)-\(floor(elapsed * 4))"
            if clockKey == cachedClockKey, let cached = cachedClockImage {
                source = cached
            } else {
            let seconds = clock.seconds + floor(elapsed * 4) / 4 * (clock.rate ?? 1)
            let w = Int(picture.extent.width), h = Int(picture.extent.height)
            guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w*4,
                                      space: color, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else {
                throw RenderError.message("Clock context unavailable")
            }
            let cx = clock.center[0], cy = Double(h)-clock.center[1], r = clock.radius
            func hand(_ angle: Double, _ length: Double, _ width: Double) {
                ctx.setStrokeColor(CGColor(red: 0.12, green: 0.11, blue: 0.10, alpha: 1))
                ctx.setLineWidth(width); ctx.setLineCap(.round)
                ctx.move(to: CGPoint(x: cx, y: cy))
                ctx.addLine(to: CGPoint(x: cx+sin(angle)*length, y: cy+cos(angle)*length))
                ctx.strokePath()
            }
            hand(seconds/43200*2*Double.pi, r*0.58, r*0.05)
            hand(seconds/3600*2*Double.pi, r*0.83, r*0.035)
            if clock.second_hand ?? true { hand(seconds/60*2*Double.pi, r*0.89, 2) }
            if let cg = ctx.makeImage() {
                source = CIImage(cgImage: cg).composited(over: picture)
                cachedClockImage = source
                cachedClockKey = clockKey
            }
            }
        }
        let scale = max(Double(job.width) / picture.extent.width, Double(job.height) / picture.extent.height) * zoom
        let tx = -(picture.extent.width * scale - Double(job.width)) * (camera?.focus[0] ?? 0.5)
        let ty = -(picture.extent.height * scale - Double(job.height)) * (1 - (camera?.focus[1] ?? 0.5))
        let base = source.transformed(by: CGAffineTransform(a: scale, b: 0, c: 0, d: scale, tx: tx, ty: ty)).cropped(to: bounds)
        var result = caption.composited(over: base)
        let duration = Double(job.frames) / Double(job.fps)
        let fade = max(0, min(1, min(t / 0.4, (duration-t) / 0.6)))
        if fade < 1 {
            result = result.applyingFilter("CIColorMatrix", parameters: [
                "inputRVector": CIVector(x: fade, y: 0, z: 0, w: 0),
                "inputGVector": CIVector(x: 0, y: fade, z: 0, w: 0),
                "inputBVector": CIVector(x: 0, y: 0, z: fade, w: 0)])
        }
        context.render(result, to: buffer, bounds: bounds, colorSpace: color)
        guard adapter.append(buffer, withPresentationTime: CMTime(value: Int64(frame), timescale: Int32(job.fps))) else {
            throw writer.error ?? RenderError.message("Frame append failed")
        }
    }
    if frame % (job.fps * 30) == 0 { print("GPU: \(frame/job.fps)/\(count/job.fps)s"); fflush(stdout) }
}
input.markAsFinished()
writer.endSession(atSourceTime: CMTime(value: Int64(count), timescale: Int32(job.fps)))
let done = DispatchSemaphore(value: 0)
writer.finishWriting { done.signal() }
done.wait()
guard writer.status == .completed else { throw writer.error ?? RenderError.message("Finalization failed") }
print("GPU complete: \(count) frames in \(Date().timeIntervalSince(started)) seconds")
