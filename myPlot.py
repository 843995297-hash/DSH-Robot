# coding=utf-8
import matplotlib.pyplot as plt
import math
import fileHandle


def data_plotAll(lw, connect):
    if lw.para[4] == 1:
        data_plotPart(lw, "Analyze data", connect1=connect)
        data_plotWhole(lw, "Original data", connect1=connect)
    else:
        # data_plotPart_2055(lw, "Analyze data", connect1=connect)
        data_plotWhole_2055_2(lw, "Original data", connect1=connect)


def firstPlot(lw, connect1=True):
    plt.cla()
    x_data = lw.original_data[0]
    y_data = lw.original_data[1]
    plt.plot(x_data, y_data, label='Peak', color='red', markersize=10)
    plt.savefig('D://lW_JianCe//FIRSTPLOT//FirstPlot1.jpg')

    if connect1 == False:
        plt.show()


def data_plotPart(lw, title, connect1=True):
    if connect1 == False:
        plt.cla()
        x_data = lw.new_data[0]
        y_data = lw.new_data[1]
        num_peak_3 = lw.new_PT[0]
        num_trough_3 = lw.new_PT[1]

        plotx = lw.transition[0]
        ploty = lw.transition[1]
        crossx = lw.cross[0]
        crossy = lw.cross[1]
        result_Jianju = lw.result[5]

        x_plot1 = []
        y_plot1 = []
        x_plot2 = []
        y_plot2 = []

        for ii in range(len(num_peak_3)):
            x_plot1.append(x_data[num_peak_3[ii]])
            y_plot1.append(y_data[num_peak_3[ii]])

        for ii in range(len(num_trough_3)):
            x_plot2.append(x_data[num_trough_3[ii]])
            y_plot2.append(y_data[num_trough_3[ii]])

        plt.plot(x_plot1, y_plot1, 'x', label='Peak', color='red', markersize=10)
        plt.plot(x_plot2, y_plot2, 'x', label='Trough', color='green', markersize=10)
        plt.plot(x_data, y_data, color='black', markersize=2)

        plt.plot(plotx, ploty, '.', label='Transition', markersize=15)
        plt.plot(crossx, crossy, '+', label='Cross', color="orange", markersize=15)
        plt.plot(crossx, crossy, color="black", markersize=2)
        plt.annotate('', xy=(crossx[0], crossy[0]), xytext=(crossx[0] - result_Jianju / 2.8, crossy[0]), size=0.01,
                     arrowprops=dict(facecolor='black', shrink=0, headwidth=5, width=0.6))  #
        plt.annotate('', xy=(crossx[1], crossy[1]), xytext=(crossx[1] + result_Jianju / 2.8, crossy[1]), size=0.01,
                     arrowprops=dict(facecolor='black', shrink=0, headwidth=5, width=0.6))  #

        # print(crossx[0] + result_Jianju / 3, crossy[0])
        # print(crossx[1] - result_Jianju / 3, crossy[1])
        plt.annotate(str(result_Jianju), xy=(crossx[0], crossy[0]), xytext=(crossx[1] + 0.2, crossy[1] + 0.1),
                     size=10)  #

        plt.xlabel('x axis')
        plt.ylabel('y axis')
        plt.legend(loc=4)
        plt.title(title)
        plt.axis('equal')
        plt.savefig(title + '_test.jpg')
        if connect1 == False:
            plt.show()


def data_plotPart_2055(lw, title, connect1=True):
    if connect1 == False:
        plt.cla()
        x_data = lw.new_data[0]
        y_data = lw.new_data[1]
        num_peak_3 = lw.new_PT[0]
        num_trough_3 = lw.new_PT[1]

        plotx = lw.transition[0]
        ploty = lw.transition[1]
        crossx = lw.cross[0]
        crossy = lw.cross[1]
        result_Jianju = lw.result[5]
        cutD = 0
        x_plot1 = []
        y_plot1 = []
        x_plot2 = []
        y_plot2 = []
        Newcrossx = crossx
        Newcrossy = crossy

        for ii in range(len(num_peak_3)):
            x_plot1.append(x_data[num_peak_3[ii]])
            y_plot1.append(y_data[num_peak_3[ii]])

        for ii in range(len(num_trough_3)):
            x_plot2.append(x_data[num_trough_3[ii]])
            y_plot2.append(y_data[num_trough_3[ii]])

        plt.plot(x_plot1, y_plot1, 'x', label='Peak', color='red', markersize=10)
        plt.plot(x_plot2, y_plot2, 'x', label='Trough', color='green', markersize=10)
        plt.plot(x_data, y_data, color='black', markersize=2)

        Newcrossx[0] = (plotx[cutD] + plotx[cutD + 1]) / 2
        Newcrossx[1] = (plotx[cutD + 4] + plotx[cutD + 5]) / 2
        Newcrossy[0] = (ploty[cutD] + ploty[cutD + 1]) / 2
        Newcrossy[1] = (ploty[cutD + 4] + ploty[cutD + 5]) / 2

        plt.plot(plotx, ploty, '.', label='Transition', markersize=15)
        plt.plot(Newcrossx, Newcrossy, '+', label='Cross', color="orange", markersize=15)
        plt.plot(Newcrossx, Newcrossy, color="black", markersize=2)
        plt.annotate('', xy=(Newcrossx[0], Newcrossy[0]), xytext=(Newcrossx[0] - result_Jianju / 2.8, Newcrossy[0]),
                     size=0.01,
                     arrowprops=dict(facecolor='black', shrink=0, headwidth=5, width=0.6))  #
        plt.annotate('', xy=(Newcrossx[1], Newcrossy[1]), xytext=(Newcrossx[1] + result_Jianju / 2.8, Newcrossy[1]),
                     size=0.01,
                     arrowprops=dict(facecolor='black', shrink=0, headwidth=5, width=0.6))  #

        plt.annotate(str(result_Jianju), xy=(Newcrossx[0], Newcrossy[0]),
                     xytext=(Newcrossx[1] + 0.2, Newcrossy[1] + 0.1), size=10)  #

        plt.xlabel('x axis')
        plt.ylabel('y axis')
        plt.legend(loc=4)
        plt.title(title)
        plt.axis('equal')
        plt.savefig(title + '_test.jpg')
        if connect1 == False:
            plt.show()


def unitVector(vec):
    sqVec = math.sqrt(pow(vec[0], 2) + pow(vec[1], 2))

    vec[0] = vec[0] / sqVec
    vec[1] = vec[1] / sqVec
    return vec


def extendPoint(p1, p2, l):
    vec = [p1[0] - p2[0], p1[1] - p2[1]]
    vec = unitVector(vec)

    p3 = [p2[0] + vec[0] * l, p2[1] + vec[1] * l]

    return p3


def midPoint(p1, p2):
    return [(p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2]


def data_plotWhole(lw, title, connect1=True):
    plt.cla()

    x_data = lw.original_data[0]
    y_data = lw.original_data[1]
    num_peak_3 = lw.original_PT[0]
    num_trough_3 = lw.original_PT[1]
    new_peak = lw.new_PT[0]
    new_trough = lw.new_PT[1]
    new_x = lw.new_data[0]
    new_y = lw.new_data[1]

    plotx = lw.transition[0]
    ploty = lw.transition[1]
    crossx = lw.cross[0]
    crossy = lw.cross[1]
    result_LuoDingGao = lw.sendLuoDingGao
    result_LuoDiGao = lw.sendLuoDiGao
    result_LuoZhongGao = lw.sendLuoZhongGao
    result_LuoGaoCha = lw.sendLuoGaoCha
    result_J1 = [lw.sendLuoJiaJiao1, lw.sendLuoJiaJiao2, round(lw.sendLuoJiaJiao1 + lw.sendLuoJiaJiao2, 3)]
    result_J2 = [lw.sendLuoJiaJiao2, lw.sendLuoJiaJiao3, round(lw.sendLuoJiaJiao2 + lw.sendLuoJiaJiao3, 3)]
    result_Jianju = lw.sendLuoJianju
    result_tanzhen = lw.tanZhen

    hrlP1 = lw.hrls[0][0]
    hrlP2 = lw.hrls[0][1]
    hrlP1_yan = lw.hrls[1][0]
    hrlP2_yan = lw.hrls[1][1]
    hrlP1_z = lw.hrls[3][0]
    hrlP2_z = lw.hrls[3][1]
    # print (lw.hrls)
    hrlLine1 = lw.hrls[0][0]
    hrlLine2 = lw.hrls[1][0]
    hrlLine3 = lw.hrls[2][0]
    hrlLine4 = lw.hrls[3][0]
    # hrlLine3= [3,lw.original_data[1][0]]
    # for i in range(len(lw.original_data[0])):
    #     if lw.original_data[0][i]>3:
    #         hrlLine3[1]= lw.original_data[1][i]
    #         break

    x_plot1 = []
    y_plot1 = []
    x_plot2 = []
    y_plot2 = []

    x_plot3 = []
    y_plot3 = []
    x_plot4 = []
    y_plot4 = []

    for ii in range(len(num_peak_3)):
        x_plot1.append(x_data[num_peak_3[ii]])
        y_plot1.append(y_data[num_peak_3[ii]])

    for ii in range(len(num_trough_3)):
        x_plot2.append(x_data[num_trough_3[ii]])
        y_plot2.append(y_data[num_trough_3[ii]])

    for ii in range(len(new_peak)):
        x_plot3.append(new_x[new_peak[ii]])
        y_plot3.append(new_y[new_peak[ii]])

    for ii in range(len(new_trough)):
        x_plot4.append(new_x[new_trough[ii]])
        y_plot4.append(new_y[new_trough[ii]])

    # 画最高 最低点
    plt.plot(x_plot1, y_plot1, 'x', label='Peak', color='red', markersize=6)
    plt.plot(x_plot2, y_plot2, 'x', label='Trough', color='green', markersize=6)
    # 高低点标定尺寸
    # print("x_plot1", x_plot3)
    # print("y_plot1", y_plot3)

    # 画整条线段
    x_plot3[-1] = x_plot4[-1]
    plt.plot(x_plot3, y_plot3, color='black', markersize=6)
    plt.plot(x_plot4, y_plot4, color='black', markersize=6)
    plt.plot([x_plot3[-1], x_plot4[-1]], [y_plot3[-1], y_plot4[-1]], color='black', markersize=6)

    # 水平线     # 虚线打印  #画螺顶高
    plt.plot([hrlP1[0], hrlP2[0]], [hrlP1[1], hrlP2[1]], linestyle='--', color='black', markersize=3)
    plt.plot([hrlP1_yan[0], hrlP2_yan[0]], [hrlP1_yan[1], hrlP2_yan[1]], linestyle='--', color='black', markersize=3)
    plt.plot([hrlP1_z[0], hrlP2_z[0]], [hrlP1_z[1], hrlP2_z[1]], linestyle='--', color='black', markersize=3)

    plt.annotate('', xy=(hrlLine1), xytext=([hrlLine1[0] + 0.55, hrlLine1[1] - 1.5]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=1, width=0.2))  #
    plt.plot([hrlLine1[0] + 0.55, hrlLine1[0] + 2], [hrlLine1[1] - 1.5, hrlLine1[1] - 1.5], color='black', markersize=6)
    plt.annotate("ø " + str(result_LuoDingGao), xy=(0, 0), xytext=(hrlLine1[0] + 0.35, hrlLine1[1] - 2.2), size=8)  #

    plt.annotate('', xy=(hrlLine2), xytext=([hrlLine2[0] + 0.15, hrlLine2[1] - 2.5]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=1, width=0.2))  #
    plt.plot([hrlLine2[0] + 0.15, hrlLine2[0] + 2], [hrlLine2[1] - 2.5, hrlLine2[1] - 2.5], color='black', markersize=6)
    plt.annotate("ø " + str(result_LuoDiGao), xy=(0, 0), xytext=(hrlLine2[0] + 0.15, hrlLine2[1] - 3.2), size=8)  #

    # print ('hrlLine3',hrlLine3)
    plt.annotate('', xy=(hrlLine3), xytext=([hrlLine3[0] + 0.15, hrlLine3[1] + 2]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=1, width=0.2))  #
    plt.plot([hrlLine3[0] + 0.15, hrlLine3[0] + 2], [hrlLine3[1] + 2, hrlLine3[1] + 2], color='black', markersize=6)
    plt.annotate("ø " + str(result_tanzhen), xy=(0, 0), xytext=(hrlLine3[0] + 0.15, hrlLine3[1] + 2.7), size=8)  #

    plt.annotate('', xy=(hrlLine4), xytext=([hrlLine4[0] + 0.45, hrlLine4[1] - 2]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=1, width=0.2))  #
    plt.plot([hrlLine4[0] + 0.45, hrlLine4[0] + 2], [hrlLine4[1] - 2, hrlLine4[1] - 2], color='black', markersize=6)
    plt.annotate("ø " + str(result_LuoZhongGao), xy=(0, 0), xytext=(hrlLine4[0] + 0.15, hrlLine4[1] - 2.7), size=8)  #

    dAnt_g1 = 3.0
    dAnt_g2 = 1.6

    # 画螺高差
    plt.annotate('', xy=(x_plot4[-1], y_plot4[-1]), xytext=(x_plot4[-1], y_plot4[-1] - dAnt_g1), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4))  #
    plt.annotate('', xy=(x_plot3[-1], y_plot3[-1]), xytext=(x_plot3[-1], y_plot3[-1] + dAnt_g2), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4))  #
    plt.annotate(str(result_LuoGaoCha), xy=(x_plot4[-1] + 0.2, y_plot4[-1]),
                 xytext=(x_plot4[-1] + 0.2, y_plot4[-1] - dAnt_g1 * 0.85), size=8)  #

    dAnt_d1 = 4
    # 螺顶高
    plt.annotate("ø"+str(result_LuoDingGao), xy=(x_plot4[-1], y_plot4[-1]), xytext=(x_plot4[-1]+dAnt_d1, y_plot4[-1]-dAnt_d1*0.5), size=8,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4))  #

    # 螺底高

    # 夹角1
    dAnt_j1 = 10
    crossJ1 = [lw.cross[2][0], lw.cross[3][0]]
    tras1J1 = [lw.transition[0][0], lw.transition[1][0]]
    tras2J1 = [lw.transition[0][2], lw.transition[1][2]]

    # 左斜线
    exp1 = extendPoint(tras1J1, crossJ1, dAnt_j1)
    # 右斜线
    exp2 = extendPoint(tras2J1, crossJ1, dAnt_j1)
    # 中线
    exp3 = extendPoint([crossJ1[0], crossJ1[1] + 5], crossJ1, dAnt_j1 * 0.82)

    # 左斜线J1
    expJ1_1 = extendPoint(tras1J1, crossJ1, dAnt_j1 * 0.7)
    expJ1_2 = extendPoint([crossJ1[0], crossJ1[1] + 5], crossJ1, dAnt_j1 * 0.7)
    expJ1_m = midPoint(expJ1_1, expJ1_2)
    expJ2_1 = extendPoint(tras2J1, crossJ1, dAnt_j1 * 0.6)
    expJ2_2 = extendPoint([crossJ1[0], crossJ1[1] + 5], crossJ1, dAnt_j1 * 0.6)
    expJ2_m = midPoint(expJ2_1, expJ2_2)

    expJ12_1 = extendPoint(tras1J1, crossJ1, dAnt_j1 * 0.95)
    expJ12_2 = extendPoint(tras2J1, crossJ1, dAnt_j1 * 0.95)
    expJ12_m = midPoint(expJ12_1, expJ12_2)

    # print ("dzk",exp1,lw.cross[2][0],lw.cross[3][0])

    # 画十字交点 上面角度
    plt.plot([exp1[0], crossJ1[0]], [exp1[1], crossJ1[1]], color='black', markersize=6)
    plt.plot([exp2[0], crossJ1[0]], [exp2[1], crossJ1[1]], color='black', markersize=6)
    plt.plot([exp3[0], crossJ1[0]], [exp3[1], crossJ1[1]], color='black', markersize=6)

    plt.annotate('', xy=(expJ1_1[0], expJ1_1[1]), xytext=(expJ1_2[0], expJ1_2[1]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4,
                                 connectionstyle="arc3,rad=0.15"))  #
    plt.annotate('', xy=(expJ1_2[0], expJ1_2[1]), xytext=(expJ1_1[0], expJ1_1[1]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4,
                                 connectionstyle="arc3,rad=-0.15"))  #
    plt.annotate(str(result_J1[0]), xy=(0, 0), xytext=(expJ1_1[0], expJ1_1[1] + 1.2), size=8)  #

    plt.annotate('', xy=(expJ2_1[0], expJ2_1[1]), xytext=(expJ2_2[0], expJ2_2[1]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4,
                                 connectionstyle="arc3,rad=-0.15"))  #
    plt.annotate('', xy=(expJ2_2[0], expJ2_2[1]), xytext=(expJ2_1[0], expJ2_1[1]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4,
                                 connectionstyle="arc3,rad=0.15"))  #
    plt.annotate(str(result_J1[1]), xy=(0, 0), xytext=(expJ2_2[0] + 0.3, expJ2_2[1] + 0.4), size=8)  #

    plt.annotate('', xy=(expJ12_1[0], expJ12_1[1]), xytext=(expJ12_2[0], expJ12_2[1]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4,
                                 connectionstyle="arc3,rad=0.15"))  #
    plt.annotate('', xy=(expJ12_2[0], expJ12_2[1]), xytext=(expJ12_1[0], expJ12_1[1]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4,
                                 connectionstyle="arc3,rad=-0.15"))  #
    plt.annotate(str(result_J1[2]), xy=(0, 0), xytext=(expJ12_m[0] - 1, expJ12_m[1] + 1.2), size=8)  #

    # 夹角1
    dAnt_j2 = 10
    crossJ2 = [lw.cross[0][0], lw.cross[1][0]]
    tras1J2 = [lw.transition[0][2], lw.transition[1][2]]
    tras2J2 = [lw.transition[0][4], lw.transition[1][4]]

    # 左斜线
    exp1 = extendPoint(tras1J2, crossJ2, dAnt_j2)
    # 右斜线
    exp2 = extendPoint(tras2J2, crossJ2, dAnt_j2)
    # 中线
    exp3 = extendPoint([crossJ2[0], crossJ2[1] - 5], crossJ2, dAnt_j2 * 0.82)

    # 左斜线J1
    expJ1_1 = extendPoint(tras1J2, crossJ2, dAnt_j2 * 0.7)
    expJ1_2 = extendPoint([crossJ2[0], crossJ2[1] - 5], crossJ2, dAnt_j2 * 0.7)
    expJ1_m = midPoint(expJ1_1, expJ1_2)
    expJ2_1 = extendPoint(tras2J2, crossJ2, dAnt_j2 * 0.6)
    expJ2_2 = extendPoint([crossJ2[0], crossJ2[1] - 5], crossJ2, dAnt_j2 * 0.6)
    expJ2_m = midPoint(expJ2_1, expJ2_2)

    expJ12_1 = extendPoint(tras1J2, crossJ2, dAnt_j2 * 0.95)
    expJ12_2 = extendPoint(tras2J2, crossJ2, dAnt_j2 * 0.95)
    expJ12_m = midPoint(expJ12_1, expJ12_2)

    # 画十字交点 下面角度
    # print ("dzk",exp1,lw.cross[2][0],lw.cross[3][0])
    plt.plot([exp1[0], crossJ2[0]], [exp1[1], crossJ2[1]], color='black', markersize=6)
    plt.plot([exp2[0], crossJ2[0]], [exp2[1], crossJ2[1]], color='black', markersize=6)
    plt.plot([exp3[0], crossJ2[0]], [exp3[1], crossJ2[1]], color='black', markersize=6)

    plt.annotate('', xy=(expJ1_1[0], expJ1_1[1]), xytext=(expJ1_2[0], expJ1_2[1]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4,
                                 connectionstyle="arc3,rad=-0.15"))  #
    plt.annotate('', xy=(expJ1_2[0], expJ1_2[1]), xytext=(expJ1_1[0], expJ1_1[1]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4,
                                 connectionstyle="arc3,rad=0.15"))  #
    plt.annotate(str(result_J2[0]), xy=(0, 0), xytext=(expJ1_1[0], expJ1_1[1] - 1.8), size=8)  #

    plt.annotate('', xy=(expJ2_1[0], expJ2_1[1]), xytext=(expJ2_2[0], expJ2_2[1]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4,
                                 connectionstyle="arc3,rad=0.15"))  #
    plt.annotate('', xy=(expJ2_2[0], expJ2_2[1]), xytext=(expJ2_1[0], expJ2_1[1]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4,
                                 connectionstyle="arc3,rad=-0.15"))  #
    plt.annotate(str(result_J2[1]), xy=(0, 0), xytext=(expJ2_2[0] + 0.3, expJ2_2[1] - 1.0), size=8)  #

    plt.annotate('', xy=(expJ12_1[0], expJ12_1[1]), xytext=(expJ12_2[0], expJ12_2[1]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4,
                                 connectionstyle="arc3,rad=-0.15"))  #
    plt.annotate('', xy=(expJ12_2[0], expJ12_2[1]), xytext=(expJ12_1[0], expJ12_1[1]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4,
                                 connectionstyle="arc3,rad=0.15"))  #
    plt.annotate(str(result_J2[2]), xy=(0, 0), xytext=(expJ12_m[0] - 1, expJ12_m[1] - 1.6), size=8)  #

    # OK NG打印
    if lw.OKNG_All == 1:
        plt.annotate("OK", xy=(0, 0), xytext=(0, expJ12_m[1]), size=25, color="Green")  #
    else:
        plt.annotate("NG", xy=(0, 0), xytext=(0, expJ12_m[1]), size=25, color="red")  #

    # 螺纹线段
    plt.plot(x_data, y_data, color='black', markersize=2)

    # 过渡点
    plt.plot(plotx, ploty, '.', label='Transition', color="royalblue", markersize=5)

    # 交点
    dAnt_c = 2
    plt.plot(crossx, crossy, '+', label='Cross', color="black", markersize=6)
    plt.plot([crossx[0], crossx[1]], [crossy[0] + dAnt_c, crossy[1] + dAnt_c], color="black", markersize=2)
    plt.plot([crossx[0], crossx[0]], [crossy[0], crossy[0] + dAnt_c * 1.3], color="black", markersize=2)
    plt.plot([crossx[1], crossx[1]], [crossy[1], crossy[1] + dAnt_c * 1.3], color="black", markersize=2)

    # 画螺间距
    plt.annotate('', xy=(crossx[0], crossy[0] + dAnt_c), xytext=(crossx[0] - result_Jianju / 2.8, crossy[0] + dAnt_c),
                 size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4))  #
    plt.annotate('', xy=(crossx[1], crossy[1] + dAnt_c), xytext=(crossx[1] + result_Jianju / 2.8, crossy[1] + dAnt_c),
                 size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4))  #
    plt.annotate(str(result_Jianju), xy=(crossx[0], crossy[0]), xytext=(crossx[1] + 0.2, crossy[1] + 0.5 + dAnt_c),
                 size=8)  #

    plt.xlabel('x axis')
    plt.ylabel('y axis')
    plt.legend(loc=2)
    plt.title(title)
    plt.axis('equal')
    plt.savefig('D://lW_JianCe//DzicsPic//DzicsPlot.jpg')
    fileHandle.fileSave()

    if connect1 == False:
        plt.show()


def data_plotWhole_2055_2(lw, title, connect1=True):
    plt.cla()
    x_data = lw.original_data[0]
    y_data = lw.original_data[1]

    #波峰区间
    newxpeak = []
    num1 = 0
    for i in range(len(lw.xpeak)):
        for j in range(len(x_data)):
            num1 = num1 + 1
            if x_data[j] == float(lw.xpeak[i] / 100):
                newxpeak.append(num1)
                # newxpeak.append(x_data[j])
        num1 = 0
    # 波谷区间
    newxtrough = []
    num1 = 0
    for i in range(len(lw.xtrough)):
        for j in range(len(x_data)):
            num1 = num1 + 1
            if x_data[j] == float(lw.xtrough[i] / 100):
                newxtrough.append(num1)
                # newxtrough.append(x_data[j])
        num1 = 0

    plotx = []
    ploty = []

    # for i in range(0, len(lw.xpeak), 2):
    #     plotx.append(lw.xtrough[i])
    #     plotx.append(lw.xtrough[i + 1])
    #     plotx.append(lw.xpeak[i])
    #     plotx.append(lw.xpeak[i + 1])
    # 波峰波谷区间组合
    Length1=len(newxpeak)
    Length2 = len(newxtrough)
    if Length1>=Length2:
        Length1=Length2
    for i in range(0, Length1, 2):
        plotx.append(newxpeak[i])
        plotx.append(newxpeak[i + 1])
        plotx.append(newxtrough[i])
        plotx.append(newxtrough[i + 1])


    for i in range(len(plotx)):
        ploty.append(y_data[plotx[i] - 1])

    for i in range(len(plotx)):
        plotx[i] = plotx[i] / 100

    crossx = [0, 0]
    crossy = [0, 0]
    cutD = lw.para[1]

    result_LuoDingGao = lw.sendLuoDingGao
    result_LuoDiGao = lw.sendLuoDiGao
    result_LuoZhongGao = lw.sendLuoZhongGao
    result_LuoGaoCha = lw.sendLuoGaoCha
    result_tanzhen = lw.tanZhen

    hrlP1 = [0, 0]
    hrlP2 = [0, 0]
    hrlP1_yan = [0, 0]
    hrlP2_yan = [0, 0]
    hrlP1_z = [0, 0]
    hrlP2_z = [0, 0]

    x_plot1 = []
    y_plot1 = []
    x_plot2 = []
    y_plot2 = []

    x_plot3 = []
    y_plot3 = []
    x_plot4 = []
    y_plot4 = []

    num1 = 0
    num2 = 0
    xnum = 0
    ynum = 0
    for i in range(0, len(newxpeak), 2):  # 计算最高点
        for j in range(newxpeak[i], newxpeak[i + 1]):
            num1 = num1 + y_data[j]
            num2 = num2 + 1
        ynum = num1 / num2
        num1=0
        num2=0
        x_plot1.append((newxpeak[i] + newxpeak[i + 1]) / 2 / 100)
        y_plot1.append(ynum)

    num1 = 0
    num2 = 0
    xnum = 0
    ynum = 0
    for i in range(0, len(newxtrough), 2):  # 计算最高低点
        for j in range(newxtrough[i], newxtrough[i + 1]):
            num1 = num1 + y_data[j]
            num2 = num2 + 1
        ynum = num1 / num2
        num1=0
        num2=0
        x_plot2.append((newxtrough[i] + newxtrough[i + 1]) / 2 / 100)
        y_plot2.append(ynum)

    # 画最高 最低点
    plt.plot(x_plot1, y_plot1, 'x', label='Peak', color='red', markersize=6)
    plt.plot(x_plot2, y_plot2, 'x', label='Trough', color='green', markersize=6)

    if cutD != 0:
        cutD = cutD * 4 - 3

    crossx[0] = (plotx[cutD] + plotx[cutD + 1]) / 2
    crossx[1] = (plotx[cutD + 2] + plotx[cutD + 3]) / 2
    crossy[0] = (ploty[cutD] + ploty[cutD + 1])
    crossy[1] = (ploty[cutD + 4] + ploty[cutD + 5])
    result_Jianju = round(abs(crossx[1]-crossx[0]),3)
    # 画整条线段
    x_plot3 = x_plot1
    y_plot3 = y_plot1
    x_plot4 = x_plot2
    y_plot4 = y_plot2

    plt.plot(x_plot3, y_plot3, color='black', markersize=6)
    plt.plot(x_plot4, y_plot4, color='black', markersize=6)

    x_plot3[-2] = x_plot4[-2]
    plt.plot([x_plot3[-2], x_plot4[-2]], [y_plot3[-2], y_plot4[-2]], color='black', markersize=6)

    dAnt_g1 = 3.0
    dAnt_g2 = 0.5
    # 画螺高差
    plt.annotate('', xy=(x_plot4[-2], y_plot4[-2]), xytext=(x_plot4[-2], y_plot4[-2] - dAnt_g1), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4))  #
    plt.annotate('', xy=(x_plot3[-2], y_plot3[-2]), xytext=(x_plot3[-2], y_plot3[-2] + dAnt_g2), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4))  #
    plt.annotate(str(result_LuoGaoCha), xy=(x_plot4[-2] + 0.2, y_plot4[-2]),
                 xytext=(x_plot4[-2] + 0.2, y_plot4[-2] - dAnt_g1 * 0.85), size=8)  #

    # 水平线     # 虚线打印  #画螺顶高
    hrlP1[0] = 0
    hrlP2[0] = x_plot1[-1]
    hrlP1[1] = y_plot1[0]
    hrlP2[1] = y_plot1[-1]

    hrlP1_z[0] = 0
    hrlP2_z[0] = x_plot2[-1]
    hrlP1_z[1] = y_plot2[0]
    hrlP2_z[1] = y_plot2[-1]

    hrlP1_yan[0] = 0
    hrlP2_yan[0] = (x_plot2[-1] + x_plot1[-1]) / 2
    hrlP1_yan[1] = (y_plot2[0] + y_plot1[0]) / 2
    hrlP2_yan[1] = (y_plot2[-1] + y_plot1[-1]) / 2

    hrlLine1 = [3, y_plot1[0]]
    hrlLine2 = [3, y_plot2[0]]
    hrlLine3 = [3, y_data[0]]
    hrlLine4 = [3, hrlP1_yan[1]]

    plt.plot([hrlP1[0], hrlP2[0]], [hrlP1[1], hrlP2[1]], linestyle='--', color='black', markersize=3)
    plt.plot([hrlP1_yan[0], hrlP2_yan[0]], [hrlP1_yan[1], hrlP2_yan[1]], linestyle='--', color='black', markersize=3)
    plt.plot([hrlP1_z[0], hrlP2_z[0]], [hrlP1_z[1], hrlP2_z[1]], linestyle='--', color='black', markersize=3)

    plt.annotate('', xy=(hrlLine1), xytext=([hrlLine1[0] + 0.55, hrlLine1[1] - 1.5]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=1, width=0.2))  #
    plt.plot([hrlLine1[0] + 0.55, hrlLine1[0] + 2], [hrlLine1[1] - 1.5, hrlLine1[1] - 1.5], color='black', markersize=6)
    plt.annotate("ø " + str(result_LuoDingGao), xy=(0, 0), xytext=(hrlLine1[0] + 0.35, hrlLine1[1] - 2.2), size=8)  #

    plt.annotate('', xy=(hrlLine2), xytext=([hrlLine2[0] + 0.15, hrlLine2[1] - 2.5]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=1, width=0.2))  #
    plt.plot([hrlLine2[0] + 0.15, hrlLine2[0] + 2], [hrlLine2[1] - 2.5, hrlLine2[1] - 2.5], color='black', markersize=6)
    plt.annotate("ø " + str(result_LuoDiGao), xy=(0, 0), xytext=(hrlLine2[0] + 0.15, hrlLine2[1] - 3.2), size=8)  #

    plt.annotate('', xy=(hrlLine4), xytext=([hrlLine4[0] + 0.45, hrlLine4[1] - 2]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=1, width=0.2))  #
    plt.plot([hrlLine4[0] + 0.45, hrlLine4[0] + 2], [hrlLine4[1] - 2, hrlLine4[1] - 2], color='black', markersize=6)
    plt.annotate("ø " + str(result_LuoZhongGao), xy=(0, 0), xytext=(hrlLine4[0] + 0.15, hrlLine4[1] - 2.7), size=8)  #

    # print ('hrlLine3',hrlLine3)
    plt.annotate('', xy=(hrlLine3), xytext=([hrlLine3[0] + 0.15, hrlLine3[1] + 2]), size=0.01,
                 arrowprops=dict(facecolor='black', shrink=0, headwidth=1, width=0.2))  #
    plt.plot([hrlLine3[0] + 0.15, hrlLine3[0] + 2], [hrlLine3[1] + 2, hrlLine3[1] + 2], color='black', markersize=6)
    plt.annotate("ø " + str(result_tanzhen), xy=(0, 0), xytext=(hrlLine3[0] + 0.15, hrlLine3[1] + 2.7), size=8)  #

    # # OK NG打印
    if lw.OKNG_All == 1:
        plt.annotate("OK", xy=(0, 0), xytext=(hrlLine4[0] + 0.15, hrlLine4[1] - 10), size=25, color="Green")  #
    else:
        plt.annotate("NG", xy=(0, 0), xytext=(hrlLine4[0] + 0.15, hrlLine4[1] - 10), size=25, color="red")  #

    # 螺纹线段
    plt.plot(x_data, y_data, color='black', markersize=2)

    # 过渡点
    plt.plot(plotx, ploty, '.', label='Transition', color="royalblue", markersize=5)

    # 交点
    dAnt_c = 3
    plt.plot(crossx, crossy, '+', label='Cross', color="black", markersize=6)
    plt.plot([crossx[0], crossx[1]], [crossy[0] + dAnt_c, crossy[1] + dAnt_c], color="black", markersize=2)
    plt.plot([crossx[0], crossx[0]], [crossy[0], crossy[0] + dAnt_c * 1.3], color="black", markersize=2)
    plt.plot([crossx[1], crossx[1]], [crossy[1], crossy[1] + dAnt_c * 1.3], color="black", markersize=2)

    # 画螺间距
    plt.annotate('', xy=(crossx[0], crossy[0] + dAnt_c), xytext=(crossx[0] - result_Jianju / 2.8, crossy[0] + dAnt_c),size=0.01,arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4))  #
    plt.annotate('', xy=(crossx[1], crossy[1] + dAnt_c), xytext=(crossx[1] + result_Jianju / 2.8, crossy[1] + dAnt_c),size=0.01,arrowprops=dict(facecolor='black', shrink=0, headwidth=3, width=0.4))
    plt.annotate(str(result_Jianju), xy=(crossx[0], crossy[0]), xytext=(crossx[1] + 0.2, crossy[1] + 0.5 + dAnt_c),size=8)

    plt.xlabel('x axis')
    plt.ylabel('y axis')
    plt.legend(loc=2)
    plt.title(title)
    plt.axis('equal')
    plt.savefig('D://lW_JianCe//DzicsPic//DzicsPlot.jpg')
    fileHandle.fileSave()

    if connect1 == False:
        plt.show()


