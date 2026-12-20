import QtQuick 2.0
import calamares.slideshow 1.0

Presentation {
    id: presentation
    Timer { interval: 7000; running: true; repeat: true; onTriggered: presentation.goToNextSlide() }

    Slide { Rectangle { anchors.fill: parent; color: "#383c4a" }
            Image { anchors.fill: parent; source: "slide1.png"; fillMode: Image.PreserveAspectFit; smooth: true } }
    Slide { Rectangle { anchors.fill: parent; color: "#383c4a" }
            Image { anchors.fill: parent; source: "slide2.png"; fillMode: Image.PreserveAspectFit; smooth: true } }
    Slide { Rectangle { anchors.fill: parent; color: "#383c4a" }
            Image { anchors.fill: parent; source: "slide3.png"; fillMode: Image.PreserveAspectFit; smooth: true } }
    Slide { Rectangle { anchors.fill: parent; color: "#383c4a" }
            Image { anchors.fill: parent; source: "slide4.png"; fillMode: Image.PreserveAspectFit; smooth: true } }
}
