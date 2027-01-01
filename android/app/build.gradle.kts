plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.compose)
}

val defaultUrl = providers.gradleProperty("panel.defaultUrl").getOrElse("")

android {
    namespace = "io.boxi.matrixpanel"
    compileSdk = 37
    compileSdkMinor = 2

    defaultConfig {
        applicationId = "io.boxi.matrixpanel"
        minSdk = 26
        targetSdk = 37
        versionCode = 2
        versionName = "1.1.0"
        buildConfigField("String", "DEFAULT_URL", "\"$defaultUrl\"")
    }

    // Release signing comes from ~/.gradle/gradle.properties (never from this repo):
    //   panel.keystore=/path/to/matrix-panel.jks  panel.keystorePassword=…  panel.keyAlias=matrix-panel  panel.keyPassword=…
    val keystore = providers.gradleProperty("panel.keystore").orNull
    signingConfigs {
        if (keystore != null) create("release") {
            storeFile = file(keystore)
            storePassword = providers.gradleProperty("panel.keystorePassword").get()
            keyAlias = providers.gradleProperty("panel.keyAlias").getOrElse("matrix-panel")
            keyPassword = providers.gradleProperty("panel.keyPassword").get()
        }
    }

    buildTypes {
        release {
            if (keystore != null) signingConfig = signingConfigs.getByName("release")
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
        }
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_21
        targetCompatibility = JavaVersion.VERSION_21
    }

    packaging {
        resources.excludes += "/META-INF/{AL2.0,LGPL2.1}"
    }
}

kotlin {
    jvmToolchain(21)
}

dependencies {
    implementation(platform(libs.compose.bom))
    implementation(libs.compose.ui)
    implementation(libs.compose.material3)
    implementation(libs.compose.material.icons)
    implementation(libs.core.ktx)
    implementation(libs.activity.compose)
    implementation(libs.lifecycle.viewmodel.compose)
    implementation(libs.coroutines.android)
    implementation(libs.zxing.core)

    testImplementation(libs.junit)
}
