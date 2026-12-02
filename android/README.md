# Kitchen phone app

A small Android app that receives suggestions and PIN approvals directly from your kitchen computer.
No third-party service is involved. It was written without being compiled or run, so expect to fix a typo or two
the first time it builds.

## Get the APK (easiest: GitHub builds it)
1. Put this folder in a GitHub repository (a private one is fine).
2. Open the repository's **Actions** tab, choose **Build Kitchen phone app**, and press **Run workflow**.
3. When it finishes, download the `kitchen-phone-debug-apk` file from the run, unzip it, and copy `app-debug.apk` to your phone.
4. On the phone, open the file and allow "install unknown apps" for whatever app you opened it from.

## Or build it yourself
Install Android Studio, choose **Open**, and pick this `android` folder. It will create the Gradle wrapper itself.
Then **Build > Build APK(s)**, or press Run with the phone plugged in.

## Pair it
1. On the computer: Phone page in the dashboard, turn it on, restart the dashboard, make a pairing code.
2. In the app, type the address shown there and the code.
3. For use away from home, install Tailscale on the computer and the phone, and use the computer's Tailscale address.
4. In the app, tap "Allow background running" so Android doesn't put it to sleep.
