plugins {
    id("com.android.application")
}

android {
    namespace = "app.kitchen.phone"
    compileSdk = 34

    defaultConfig {
        applicationId = "app.kitchen.phone"
        minSdk = 26
        targetSdk = 34
        versionCode = 1
        versionName = "1.0"
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    lint {
        abortOnError = false
    }
}
// No dependencies on purpose: the app uses only what Android itself provides.
