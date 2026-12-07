plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

android {
    namespace = "app.amharicbible"
    compileSdk = 34

    defaultConfig {
        applicationId = "app.amharicbible"
        minSdk = 26
        targetSdk = 34
        versionCode = (project.findProperty("versionCode") as String?)?.toInt() ?: 1
        versionName = (project.findProperty("versionName") as String?) ?: "1.0.0"

        // Chaquopy's Python 3.12 has no 32-bit builds, so arm64 phones/tablets + x86_64 emulators.
        ndk { abiFilters += listOf("arm64-v8a", "x86_64") }
    }

    // Optional release signing: CI passes these via env vars (see .github/workflows/build.yml).
    val ksPath = System.getenv("KEYSTORE_PATH")
    // One fixed key shared by every build (committed in /signing). Android only lets an app be updated in place
    // when the new APK is signed with the SAME key, so a key that changes per build forces an uninstall.
    val sharedKs = rootProject.file("signing/amharicbible.jks")
    signingConfigs {
        if (sharedKs.exists()) {
            create("shared") {
                storeFile = sharedKs
                storePassword = "amharicbible"
                keyAlias = "amharicbible"
                keyPassword = "amharicbible"
            }
        }
        if (ksPath != null && file(ksPath).exists()) {
            create("release") {
                storeFile = file(ksPath)
                storePassword = System.getenv("KEYSTORE_PASSWORD")
                keyAlias = System.getenv("KEY_ALIAS")
                keyPassword = System.getenv("KEY_PASSWORD")
            }
        }
    }

    buildTypes {
        debug {
            signingConfig = signingConfigs.findByName("shared") ?: signingConfigs.getByName("debug")
            applicationIdSuffix = ".debug"
            versionNameSuffix = "-debug"
        }
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            signingConfig = signingConfigs.findByName("release") ?: signingConfigs.findByName("shared")
                ?: signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
    packaging { resources.excludes += "/META-INF/{AL2.0,LGPL2.1}" }

    // The databases ship as gzip parts (already compressed) and are unpacked on first launch.
    androidResources { noCompress += listOf("ttf", "otf", "gz") }
}

chaquopy {
    defaultConfig {
        version = "3.12"
        // Everything under app/src/main/python is the backend (stdlib only: sqlite3, json, zipfile, re ...).
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.activity:activity-ktx:1.9.2")
    implementation("androidx.webkit:webkit:1.11.0")
}
