import AppKit
import CoreLocation
import Foundation

// Only explicit setup may request access. It never returns coordinates; doctor only reads status.
enum Mode: String {
    case status = "--status"
    case authorize = "--authorize"
    case locate = "--locate"
}

func reply(_ payload: [String: Any]) -> Never {
    var message = payload
    message["v"] = 1
    guard let data = try? JSONSerialization.data(withJSONObject: message) else { exit(1) }
    FileHandle.standardOutput.write(data)
    exit(0)
}

final class Probe: NSObject, CLLocationManagerDelegate {
    let manager = CLLocationManager()
    let mode: Mode
    var requested = false
    var locating = false
    var rejectedFix = false
    var inaccurateFix = false

    init(_ mode: Mode) {
        self.mode = mode
        super.init()
    }

    func start() {
        DispatchQueue.main.asyncAfter(deadline: .now() + (mode == .authorize ? 90 : 10)) {
            if self.inaccurateFix { reply(["error": "location_inaccurate"]) }
            reply(["error": self.rejectedFix ? "location_invalid" : "location_timeout"])
        }
        manager.delegate = self
        checkAuthorization()
    }

    func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        checkAuthorization()
    }

    func checkAuthorization() {
        guard CLLocationManager.locationServicesEnabled() else { reply(["error": "location_disabled"]) }
        switch manager.authorizationStatus {
        case .notDetermined:
            guard mode == .authorize else { reply(["error": "location_not_determined"]) }
            if !requested {
                requested = true
                // An LSUIElement started from a shell isn't necessarily in use.
                // On macOS requesting authorization alone can silently do nothing.
                NSApp.activate(ignoringOtherApps: true)
                manager.requestWhenInUseAuthorization()
                manager.startUpdatingLocation()
            }
        case .denied, .restricted:
            reply(["error": "location_denied"])
        case .authorizedAlways:
            guard mode == .locate else {
                if requested { manager.stopUpdatingLocation() }
                reply(["status": "authorized"])
            }
            if !locating {
                locating = true
                manager.desiredAccuracy = kCLLocationAccuracyBest
                // The first event can be a cached fix. Stop at the first usable one.
                manager.startUpdatingLocation()
            }
        default:
            reply(["error": "location_unavailable"])
        }
    }

    func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard locating else {
            if mode == .authorize { checkAuthorization() }
            return
        }
        for fix in locations.reversed() {
            let accuracy = fix.horizontalAccuracy
            guard CLLocationCoordinate2DIsValid(fix.coordinate), accuracy.isFinite, accuracy >= 0,
                  (-60.0...5.0).contains(fix.timestamp.timeIntervalSinceNow) else {
                rejectedFix = true
                continue
            }
            if accuracy > 500 {
                inaccurateFix = true
                continue
            }
            manager.stopUpdatingLocation()
            let formatter = ISO8601DateFormatter()
            formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
            reply(["lat": fix.coordinate.latitude, "lng": fix.coordinate.longitude,
                   "horizontalAccuracyM": accuracy, "timestamp": formatter.string(from: fix.timestamp)])
        }
    }

    func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        if let failure = error as? CLError {
            if failure.code == .locationUnknown { return } // transient; keep the original deadline
            if failure.code == .denied {
                reply(["error": CLLocationManager.locationServicesEnabled() ? "location_denied" : "location_disabled"])
            }
        }
        reply(["error": "location_unavailable"])
    }
}

guard CommandLine.arguments.count == 2, let mode = Mode(rawValue: CommandLine.arguments[1]) else {
    reply(["error": "helper_incompatible"])
}
let app = NSApplication.shared
let probe = Probe(mode)
DispatchQueue.main.async { probe.start() }
app.run()
