import cv2
import os
import face_recognition

name = input("Enter Student Name: ")
student_id = input("Enter Student ID: ")

folder_name = f"{student_id}_{name}"
path = "dataset/" + folder_name

if not os.path.exists(path):
    os.makedirs(path)

cam = cv2.VideoCapture(0)

face_detector = cv2.CascadeClassifier(
    cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
)

# ----------------------
# CHECK DUPLICATE FACE
# ----------------------

def duplicate_face(frame):

    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)

    enc = face_recognition.face_encodings(rgb)

    if len(enc) == 0:
        return False

    new_encoding = enc[0]

    for folder in os.listdir("dataset"):

        folder_path = os.path.join("dataset", folder)

        for img in os.listdir(folder_path):

            img_path = os.path.join(folder_path, img)

            image = face_recognition.load_image_file(img_path)

            encoding = face_recognition.face_encodings(image)

            if len(encoding) > 0:

                match = face_recognition.compare_faces(
                    [encoding[0]], new_encoding, tolerance=0.45
                )

                if True in match:
                    return True

    return False


print("Camera started... Look at the camera")

ret, frame = cam.read()

if duplicate_face(frame):
    print("❌ This face already exists in dataset")
    cam.release()
    exit()

count = 0

while True:

    ret, img = cam.read()

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    faces = face_detector.detectMultiScale(gray,1.3,5)

    for (x,y,w,h) in faces:

        count += 1

        face = gray[y:y+h, x:x+w]

        file_path = f"{path}/{count}.jpg"

        cv2.imwrite(file_path, face)

        cv2.rectangle(img,(x,y),(x+w,y+h),(0,255,0),2)

        cv2.putText(img,f"Images {count}/100",
                    (10,30),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    1,(0,255,0),2)

    cv2.imshow("Registering Face",img)

    if cv2.waitKey(1) == 27 or count >= 100:
        break

cam.release()
cv2.destroyAllWindows()

print("✅ Student Registered Successfully")