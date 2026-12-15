import os
import time
import shutil
import datetime


def fileCapacity(FILE_DIR):
    s=0
    for root, dirs, files in os.walk(FILE_DIR):
        for f in files:
            s=s+os.path.getsize(os.path.join(root, f))
    return s/1024/1024  #单位为MB


def fileRemove(s_dir):
    # try:
    #     # 使用shutil模块
    #     shutil.rmtree(s_dir)
    # except (PermissionError, OSError):
    #     time.sleep(1)
    #     shutil.rmtree(s_dir)
    # except Exception as error:
    #     os.system('rd /s/q %s' % s_dir)

    if os.path.exists(s_dir):
        os.remove(s_dir)
        #print('remove file: %s' % s_dir)
    else:
        print('no such file: %s' % s_dir)


def copy_rename_file(sample,new_path,file_name):
    if not os.path.exists(new_path):
        os.makedirs(new_path)
    new_file = os.path.join(new_path, file_name)
    shutil.copy(sample, new_file)
    #print('复制并重命名后的文件完整路径：',new_file)
    return new_file


def fileManage(FILE_DIR):
    i = 0
    # while True:
    # 获取文件夹容量
    file_capacity = fileCapacity(FILE_DIR)

    if file_capacity<100:
        return

    # if file_capacity>50:
    ITEMS = os.listdir(FILE_DIR)  # FILE_DIR中的所有文件

    #print (ITEMS)
    create_time = []
    file_name = []
    index = 0
    for names in ITEMS:
        index = index+1
        filename = FILE_DIR +"\\"+ names
        file_name.append(filename)
        create_time.append(os.path.getmtime(filename))  # 获取文件的修改时间
    dit = {}
    # 将两个list转换为dict
    dit = dict(zip(create_time, file_name))
    #print(dit)
    # 根据dit的key对dit进行排序（变为list）
    dit = sorted(dit.items(), key=lambda d: d[-1], reverse=False)

    file_location = dit[0][1]
    fileRemove(file_location)
    return

def fileSave():
    curr_time = datetime.datetime.now()
    time_str = curr_time.strftime("%Y_%m_%d_%H_%M_%S")
    copy_rename_file("D:\\lW_JianCe\\data_luowen\\Example.csv","D:\\lW_JianCe\\DZICS_CSVDATA","XY_Data_"+time_str+".csv")
    copy_rename_file("D:\\lW_JianCe\\DzicsPic\\DzicsPlot.jpg","D:\\lW_JianCe\\DZICS_PLOT","PLOT_Data_"+time_str+".jpg")

    fileManage("D:\\DZICS_CSVDATA")
    fileManage("D:\\DZICS_PLOT")


#fileSave()
#fileManage("D:\\DZICS_PICTURES")