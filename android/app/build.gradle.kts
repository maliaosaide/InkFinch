import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// 正式发布只从本机读取签名材料；仓库不保存密钥或口令。
// 默认查找 android/keystore.properties，也可用 INKFINCH_KEYSTORE_PROPERTIES 指向仓库外的文件。
val signingPropertiesFile = System.getenv("INKFINCH_KEYSTORE_PROPERTIES")
    ?.let { rootProject.file(it) }
    ?: rootProject.file("keystore.properties")
val signingProperties = Properties()
if (signingPropertiesFile.isFile) {
    signingPropertiesFile.inputStream().use { signingProperties.load(it) }
}
val signingKeys = listOf("storeFile", "storePassword", "keyAlias", "keyPassword")
if (signingPropertiesFile.isFile && signingKeys.any { signingProperties.getProperty(it).isNullOrBlank() }) {
    throw GradleException("正式签名配置缺少: ${signingKeys.filter { signingProperties.getProperty(it).isNullOrBlank() }.joinToString()}")
}

// 手机看板只加载 APK 自带的页面。构建时从 server/web 复制同一份源码，
// 不维护第二套看板；这部分界面更新需要同步发布 APK。
// 只打包看板真正用到的文件，设置页和服务端控制台留在 Mac 上。
val webAssets = layout.buildDirectory.dir("generated/webAssets")
val syncWebAssets by tasks.registering(Sync::class) {
    from(File(rootProject.projectDir.parentFile, "server/web")) {
        include("index.html", "board.js", "reply.js", "app.css", "inkfinch.svg")
    }
    into(webAssets)
}

android {
    namespace = "com.agentdesk.app"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.agentdesk.app"
        minSdk = 29
        targetSdk = 34
        versionCode = 12
        versionName = "0.8.3"
    }

    signingConfigs {
        if (signingPropertiesFile.isFile) {
            create("release") {
                storeFile = rootProject.file(signingProperties.getProperty("storeFile"))
                storePassword = signingProperties.getProperty("storePassword")
                keyAlias = signingProperties.getProperty("keyAlias")
                keyPassword = signingProperties.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            if (signingPropertiesFile.isFile) {
                signingConfig = signingConfigs.getByName("release")
            }
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }

    packaging {
        resources {
            // coroutines 自带的调试探针不进入正式客户端。
            excludes += "**/DebugProbesKt.bin"
        }
    }

    sourceSets["main"].assets.srcDir(webAssets)
}

// 打包资源前先执行复制任务，否则生成目录是空的。
tasks.named("preBuild") { dependsOn(syncWebAssets) }

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.webkit:webkit:1.11.0")
    testImplementation("junit:junit:4.13.2")
    // JVM 单元测试里 Android 的 org.json 是桩件，换成本实现才能真正解析消息。
    testImplementation("org.json:json:20240303")
}
