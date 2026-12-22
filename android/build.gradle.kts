// Classic plugin classpath (instead of plugins { id(...) version ... }) so the build works from the
// Gradle cache alone: it does not need the plugin-marker artifacts.
buildscript {
    repositories {
        google()
        mavenCentral()
    }
    dependencies {
        classpath("com.android.tools.build:gradle:8.6.0")
        classpath("org.jetbrains.kotlin:kotlin-gradle-plugin:1.9.25")
    }
    // The Android plugin asks for Kotlin 1.9.24 libraries; use the 1.9.25 ones that come with the Kotlin plugin.
    configurations.classpath {
        resolutionStrategy.eachDependency {
            if (requested.group == "org.jetbrains.kotlin" && requested.version == "1.9.24") useVersion("1.9.25")
        }
    }
}
